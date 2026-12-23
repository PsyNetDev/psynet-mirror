"""PsyNet recruiter integrations.

This module wraps Dallinger's recruiter classes (Prolific and generic/CLI) and
implements PsyNet-specific recruiters (Lucid and LabRecruiter). Recruiters
own the participant lifecycle at the platform boundary: opening and closing
recruitment, routing participants back to the platform at the end of the
experiment, and paying base payments and bonuses.

Key design constraints for maintainers:

- Recruiter classes are typically composed as ``PsyNet<X>RecruiterMixin`` plus
  the corresponding Dallinger recruiter, so PsyNet behavior layers on top of
  Dallinger's via the MRO. Mixin overrides should call ``super()`` where the
  Dallinger implementation is still wanted.
- End-of-experiment payment flows differ per platform. For Prolific,
  local submit is the success path: PsyNet completes the submission
  server-side (``COMPLETE`` with a researcher-actor code), Prolific pays
  ``base_payment`` or the fixed screen-out reward, and PsyNet tops up with
  a bonus. Unsuccessful (failed/errored) participants use the
  ``UNSUCCESSFUL`` screen-out code when ``prolific_pay_unsuccessful`` is
  enabled (the default; see
  ``PsyNetProlificRecruiterMixin.completion_codes_and_actions``), or are
  asked to return their submission for a bonus (the legacy fallback when
  ``prolific_pay_unsuccessful = false``).
- Payment is split into decide / record / transfer. ``decide_payment``
  returns a ``PaymentDecision`` (status, platform base, bonus)
  from the participant's outcome and recruiter policy; ``record_payment``
  writes those fields onto the participant; ``report_submission_outcome``
  reports the terminal outcome and delegates real bonus transfers to
  ``reward_bonus`` by default. Recruiters with ``reports_zero_outcomes``
  (Lab Recruiter, Lucid) also report zero bonuses through that hook, and
  implement the outcome there. Calling ``reward_bonus`` on those recruiters
  raises. ``False`` means the platform rejected the report or transfer.
  ``Experiment.on_recruiter_submission_complete`` owns this sequence,
  always re-recording status and platform base, and uses ``bonus_status``
  to skip a repeat transfer. PsyNet posts a bonus automatically at most
  once per participant. A failed transfer still continues recruitment,
  stores the amount on ``planned_bonus``, sets ``bonus_status`` to
  unconfirmed, and records ``bonus_attempt_detail`` from the last pay
  attempt. The Participants dashboard lists everyone who needs that
  review. Opening a participant polls the platform (Prolific
  ``bonus_payments`` and submission status, which may lag a POST) and
  shows those facts in the participant table, with Pay bonus or Dismiss
  when review is needed. ``reward_bonus`` returns ``False`` if the
  platform rejected the transfer. PsyNet does not call Dallinger's unused
  ``data_check`` / ``attention_check`` hooks.
- After Submit, Prolific participants go to a PsyNet confirmation page
  (timeline after error Submit, recruiter-exit after Finish). They are
  not redirected to enter a completion code.
"""

import hashlib
import hmac
import json
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil, isfinite
from urllib.parse import urlsplit

import dallinger.recruiters
import dominate
import pandas as pd
import requests
from dallinger import db
from dallinger.config import get_config
from dallinger.notifications import admin_notifier, get_mailer
from dallinger.prolific import ProlificServiceException
from dallinger.recruiters import (
    DevRecruiter,
    MockRecruiter,
    RecruitmentStatus,
    RedisStore,
    alphanumeric_code,
    handle_recruitment_error,
)
from dallinger.utils import get_base_url
from markupsafe import Markup
from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, select
from sqlalchemy.orm import relationship
from sqlalchemy.orm.exc import MultipleResultsFound, NoResultFound
from sqlalchemy.sql import func

from . import exit as exit_domain
from .consent import AudiovisualConsent, LucidConsent, OpenScienceConsent
from .data import SQLBase, SQLMixin, register_table
from .db import _check_external_call_allowed, _commit_external_call_state
from .lucid import DevLucidService, LucidService, get_lucid_service
from .notifier import _alert_researcher
from .page import InfoPage
from .participant import (
    BONUS_STATUS_CAPPED,
    BONUS_STATUS_SUCCESS,
    BONUS_STATUS_UNCONFIRMED,
    NO_BONUS_ATTEMPT_RESULT,
    Participant,
    _lock_and_load_participant,
    bonus_is_settled,
    bonus_needs_review,
    bonus_transfer_already_claimed,
    clear_platform_base_unpaid,
    record_bonus_attempt_detail,
    record_platform_base_retry,
    stop_platform_base_retries,
)
from .timeline import (
    AsyncCodeBlock,
    CodeBlock,
    PageMaker,
    Response,
    TimelineLogic,
    conditional,
    join,
    while_loop,
)
from .utils import (
    get_descendent_class_by_name,
    get_logger,
    get_translator,
    render_template_with_translations,
)

logger = get_logger()

PROLIFIC_MESSAGE_FIELD_ALIASES = {
    "sender_id": ("sender_id", "sender"),
    "sent_at": ("sent_at", "datetime_created"),
}


RETRIABLE_PROLIFIC_RETURN_LOOKUP_STATUSES = {408, 429, 500, 502, 503, 504}
RETURN_FOR_BONUS_PAYMENT_MAX_WAIT = 60.0

# Prolific completion-code type used for participants who fail or error out of
# the experiment. See ``PsyNetProlificRecruiterMixin.completion_codes_and_actions``.
PROLIFIC_UNSUCCESSFUL_CODE_TYPE = "UNSUCCESSFUL"

# The Prolific completion-code action that pays a fixed screen-out reward.
# Prolific allows at most one completion code with this action per study.
PROLIFIC_SCREEN_OUT_ACTION = "FIXED_SCREEN_OUT_PAYMENT"


#: Default fixed screen-out reward (in currency units) paid to unsuccessful
#: participants. Prolific requires this to be strictly less than the study's
#: base payment, so studies with ``base_payment <= 0.25`` must set
#: ``prolific_unsuccessful_base_payment`` explicitly (or disable the feature).
PROLIFIC_DEFAULT_UNSUCCESSFUL_BASE_PAYMENT = 0.25

# Researcher-actor copy of DEFAULT. COMPLETE only accepts researcher-actor codes.
PROLIFIC_DEFAULT_RESEARCHER_CODE_TYPE = "DEFAULT_RESEARCHER"
PROLIFIC_PAID_SUBMISSION_STATUSES = ("APPROVED", "SCREENED OUT")
PROLIFIC_UNPAYABLE_SUBMISSION_STATUSES = ("REJECTED", "RETURNED")
PROLIFIC_COMPLETABLE_SUBMISSION_STATUSES = ("ACTIVE", "TIMED-OUT")
PROLIFIC_PLATFORM_BASE_RETRY_LIMIT = 5


def _bonus_payments_total(bonus_payments) -> float:
    """Convert Prolific ``bonus_payments`` (pence/cents) to currency units."""
    if not bonus_payments:
        return 0.0
    return round(sum(bonus_payments) / 100.0, 2)


def _without_matching_bonus_entry(bonus_payments, amount):
    """Drop one Prolific ``bonus_payments`` entry matching ``amount``.

    ``bonus_payments`` is in subcurrency (pence/cents); ``amount`` is in
    currency units. Only the first match is removed.
    """
    if not bonus_payments or not amount:
        return bonus_payments
    match = int(round(float(amount) * 100))
    remaining = list(bonus_payments)
    for index, entry in enumerate(remaining):
        if int(round(entry)) == match:
            del remaining[index]
            break
    return remaining


def _fetch_prolific_submission(prolificservice, assignment_id: str) -> dict | None:
    """Quiet raw submission GET via Dallinger.

    Uses ``ProlificService.get_participant_submission(..., translate=False)``.
    That path goes through ``_req``, so ``DevProlificService`` can mock it,
    keeps ``bonus_payments``, and returns ``None`` on a miss.
    """
    return prolificservice.get_participant_submission(assignment_id, translate=False)


@dataclass(frozen=True)
class PlatformPaymentView:
    """What the recruitment platform currently reports for a participant.

    ``supported`` is False when this recruiter cannot poll. ``bonus`` is
    ``None`` when a supported lookup failed. Prolific pay is asynchronous,
    so ``bonus`` can lag a successful POST.
    """

    supported: bool
    bonus: float | None = None
    submission_status: str | None = None


def latest_participant_for_assignment(assignment_id):
    """Return the most recent participant with this assignment id, or ``None``.

    Unlike ``Experiment.get_participant_from_assignment_id``, this lookup is
    tolerant: it returns ``None`` when no participant matches and the newest
    row when several do, making it suitable for best-effort contexts such as
    error pages and approval hooks.
    """
    if not assignment_id:
        return None
    return (
        Participant.query.filter_by(assignment_id=assignment_id)
        .order_by(Participant.id.desc())
        .first()
    )


def _latest_participant_for_worker_id(worker_id, for_update=False):
    """Return the most recent participant with this worker id, or ``None``."""
    if not worker_id:
        return None
    if not for_update:
        return (
            Participant.query.filter_by(worker_id=worker_id)
            .order_by(Participant.id.desc())
            .first()
        )
    locked_id = db.session.execute(
        select(Participant.id)
        .where(Participant.worker_id == worker_id)
        .order_by(Participant.id.desc())
        .limit(1)
        .with_for_update()
    ).scalar()
    if locked_id is None:
        return None
    # This transaction already holds the row, so NOWAIT cannot fail and the
    # helper skips a second lock.
    return _lock_and_load_participant(Participant.query, locked_id, nowait=True)


def _prolific_error_status(error: ProlificServiceException):
    try:
        payload = json.loads(str(error))
    except json.JSONDecodeError:
        return None

    try:
        return payload["response"]["error"]["status"]
    except (KeyError, TypeError):
        return None


def _prolific_lookup_error_is_retriable(error: Exception) -> bool:
    """Return whether a failed Prolific lookup is worth retrying.

    Connection errors and timeouts reach PsyNet as a
    ``ProlificServiceException`` whose payload has an ``error`` but no
    ``response``.
    """
    try:
        payload = json.loads(str(error))
    except json.JSONDecodeError:
        return False
    if isinstance(payload, dict) and "error" in payload and "response" not in payload:
        return True
    return _prolific_error_status(error) in RETRIABLE_PROLIFIC_RETURN_LOOKUP_STATUSES


def _recruiter_class_by_name(name):
    try:
        return get_descendent_class_by_name(dallinger.recruiters.Recruiter, name)
    except AssertionError:
        return None


def named_recruiter_class(config=None):
    """Return the class of the recruiter named in the configuration, or ``None``.

    Unlike :func:`configured_recruiter_class`, this ignores the debug-mode
    stand-in and replay mode, so it gives the recruiter that a deployment
    will use. It returns ``None`` when no recruiter is named or the name is
    unknown.
    """
    if config is None:
        config = get_config()
    name = config.get("recruiter", None)
    return _recruiter_class_by_name(name) if name else None


def configured_recruiter_class(config=None):
    """Return the recruiter class that the configuration selects.

    This mirrors :func:`dallinger.recruiters.from_config` without
    instantiating the recruiter, which can be expensive (for example, building
    a Prolific API client). Use it when only the recruiter type matters.

    Parameters
    ----------
    config :
        Dallinger configuration; defaults to the active configuration.

    Returns
    -------
    class or None
        The recruiter class, or ``None`` if the configured name is unknown
        in debug mode (where ``from_config`` also returns ``None``).
    """
    config = config or get_config()
    if config.get("replay"):
        return dallinger.recruiters.HotAirRecruiter

    name = config.get("recruiter", None)
    recruiter_class = _recruiter_class_by_name(name) if name is not None else None
    if recruiter_class is not None and issubclass(
        recruiter_class,
        (dallinger.recruiters.BotRecruiter, dallinger.recruiters.MultiRecruiter),
    ):
        return recruiter_class

    if config.get("mode") == "debug":
        if recruiter_class is not None:
            if issubclass(recruiter_class, MockRecruiter):
                return recruiter_class
            if issubclass(recruiter_class, dallinger.recruiters.ProlificRecruiter):
                return _recruiter_class_by_name("devprolific")
        return _recruiter_class_by_name(
            config.get("debug_recruiter", "HotAirRecruiter")
        )

    if recruiter_class is not None:
        return recruiter_class
    if name:
        raise NotImplementedError("No such recruiter {}".format(name))
    return dallinger.recruiters.MTurkRecruiter


def recruits_real_participants(config=None):
    """Return why the configured recruitment may bring real participants, or ``None``.

    Live mode and any recruiter other than the test ones (development and
    mock recruiters, Hot Air, generic, bots and simulated participants) may
    bring real participants.
    """
    config = config or get_config()
    if config.get("mode", None) == "live":
        return "the experiment runs in live mode"
    recruiter_class = configured_recruiter_class(config)
    if recruiter_class is None:
        return "the experiment's recruiter could not be identified"
    if issubclass(
        recruiter_class,
        (
            DevRecruiter,
            MockRecruiter,
            dallinger.recruiters.HotAirRecruiter,
            dallinger.recruiters.BotRecruiter,
            dallinger.recruiters.SimulatedRecruiter,
            GenericRecruiter,
        ),
    ):
        return None
    return f"the experiment recruits with {recruiter_class.__name__}"


def _abandon_overdue_participants(participants):
    """Mark participants abandoned from Dallinger's clock and commit.

    The clock's ``sessions_scope()`` does not commit, so the recruiter's
    ``notify_duration_exceeded`` must, as Dallinger's own recruiters do.
    """
    for participant in participants:
        participant.status = "abandoned"
    db.session.commit()


def _zero_recruitment_response() -> dict:
    """Return the standard ``open_recruitment`` payload when ``n <= 0``."""
    return {
        "items": [],
        "message": "No new participants required; recruitment was not opened.",
    }


def _is_redeploying_from_archive() -> bool:
    """Return whether this deployment is redeploying from an exported archive."""
    from . import deployment_info

    try:
        return bool(deployment_info.read("redeploying_from_archive"))
    except (FileNotFoundError, KeyError):
        return False


class PsyNetRecruiterMixin:
    """PsyNet behavior shared by all recruiters, including payment and early exit."""

    show_early_exit_button = False
    # Deprecated aliases of ``show_early_exit_button``. Prefer the early-exit name
    # in new code; Lucid still sets the aliases so older templates keep working.
    show_abort_button = False
    show_termination_button = False
    reports_zero_outcomes = False
    supported_early_exit_paths = frozenset(
        {
            exit_domain.ExitPath.END_SESSION,
            exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT,
        }
    )

    #: Whether ``max_concurrent_participants`` may hold newcomers on the start
    #: page. Only open-link recruiters support it; see :mod:`psynet.capacity`.
    supports_max_concurrent_participants = False

    #: Whether participants are shown their accumulated reward when the
    #: experiment does not say either way. Recruiters that disburse money
    #: through a platform show it; local and generic recruitment does not,
    #: because in those cases PsyNet cannot pay anyone and quoting a figure
    #: promises something the experimenter has to honour by hand.
    shows_reward_by_default = True

    def report_submission_outcome(self, participant, amount, reason):
        """Report the terminal outcome, transferring a real bonus if needed.

        Most recruiters have no separate outcome callback, so sub-cent
        amounts are a no-op and real bonuses use ``reward_bonus``. Recruiters
        whose bonus endpoint is also their terminal outcome callback can
        override this method to report every amount, including zero. Raises
        inside timeline steps, even for sub-cent amounts.
        """
        _check_external_call_allowed()
        if amount < 0.01:
            return True
        return self.reward_bonus(participant, amount, reason)

    def after_rejected_consent(self, experiment, participant):
        """Hook run when the participant rejects consent and never reaches submission.

        PsyNet runs it in a worker process after the participant's request
        commits, without making them wait, so it may call the recruitment
        platform. It has no Flask request context.
        """

    def terminate_participant(
        self,
        participant=None,
        assignment_id=None,
        reason=None,
        details=None,
        *,
        raise_on_error=False,
    ):
        raise NotImplementedError

    def execute_early_exit_plan(
        self, experiment, participant, plan: exit_domain.ExitPlan
    ) -> None:
        """Execute a server-owned early-exit plan.

        Marks the participant as having left and fails them without entering
        ``unsuccessful_end``. Callers choose the terminal branch afterwards.
        """
        del experiment
        if plan.path not in self.supported_early_exit_paths:
            raise ValueError(
                f"{self.__class__.__name__} cannot execute early-exit path "
                f"{plan.path.value!r}."
            )
        participant.early_exited = True
        if participant.module_state:
            participant.module_state.mark_early_exited()
        if not participant.failed:
            if plan.context is exit_domain.ExitContext.ERROR_RECOVERY:
                reason = "error_recovery"
            elif plan.path is exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT:
                reason = "early_exit_without_payment"
            else:
                reason = "early_exit"
            # Leave and recovery Continue choose the terminal branch after
            # this call. Skip-page recovery has already failed the
            # participant without entering unsuccessful_end.
            participant.fail(reason, redirect_to_end=False)

    def shows_error_recovery_page(self, plan: exit_domain.ExitPlan) -> bool:
        """Return whether tracked fatal recovery presents a participant page.

        Generic, HotAir, and lab recruiters have nothing to ask after an
        error, so PsyNet commits the plan on the server without a Continue
        or Submit control. The participant still sees that an error occurred.
        Do not infer this from ``button_label is None``. Custom recruiters
        that present recovery UI must override this method; a custom
        ``error_page_presentation`` with a button is not enough.
        """
        del plan
        return False

    def _check_stale_error_page_override(self) -> None:
        """Reject a custom recruiter that only implements the removed hook."""
        for cls in type(self).__mro__:
            if "error_page_presentation" in cls.__dict__:
                return
            if "error_page_content" in cls.__dict__:
                raise RuntimeError(
                    "Overriding recruiter `error_page_content` is no longer "
                    "supported. Override `error_page_presentation` instead."
                )

    def error_page_presentation(
        self,
        *,
        participant=None,
        plan: exit_domain.ExitPlan | None = None,
        assignment_id: str | None = None,
        external_submit_url: str | None = None,
        contact_address: str | None = None,
    ) -> exit_domain.ErrorRecoveryPresentation:
        """Describe error-page copy and any recruiter handoff."""
        self._check_stale_error_page_override()
        del external_submit_url
        _p = get_translator(context=True)
        if participant is not None:
            assignment_id = participant.assignment_id
        contact_message = None
        if contact_address:
            if assignment_id:
                contact_message = _p(
                    "early_exit_error",
                    "If you need to contact the researcher about this error, write "
                    "to {EMAIL} and quote reference code {REFERENCE_CODE}.",
                ).format(
                    EMAIL=contact_address,
                    REFERENCE_CODE=assignment_id,
                )
            else:
                contact_message = _p(
                    "early_exit_error",
                    "If you need to contact the researcher about this error, "
                    "write to {EMAIL}.",
                ).format(EMAIL=contact_address)
        if participant is None:
            return exit_domain.ErrorRecoveryPresentation(
                message=self._error_recovery_body(responses_saved=False),
                researcher_contact_message=contact_message,
            )
        return exit_domain.ErrorRecoveryPresentation(
            message=self._error_recovery_body(
                _p("early_exit_error", "You may close this page."),
                responses_saved=True,
            ),
            researcher_contact_message=contact_message,
        )

    def _error_recovery_body(self, *continuations: str, responses_saved: bool) -> str:
        """Build the error-page paragraph under ``An error occurred``."""
        _p = get_translator(context=True)
        parts = [
            _p(
                "early_exit_error",
                "Unfortunately an error occurred and we cannot continue.",
            )
        ]
        if responses_saved:
            parts.append(
                _p(
                    "early_exit_error",
                    "However, your responses so far have been saved.",
                )
            )
        parts.extend(part for part in continuations if part)
        return " ".join(parts)

    def prepare_error_recovery(self, participant) -> None:
        """Perform recruiter bookkeeping before rendering error recovery."""
        del participant

    def gates_early_exit_on_reward(self) -> bool:
        """Return whether paid early exit requires the reward threshold.

        Recruiters that do not pay through PsyNet never gate on reward: leaving
        simply ends the session. Lucid overrides :meth:`early_exit_allowed`
        instead, because termination must always be available.
        """
        return bool(self.shows_reward_by_default)

    def plan_exit(
        self,
        experiment,
        participant,
        context: exit_domain.ExitContext,
    ) -> exit_domain.ExitPlan:
        """Plan one terminal participant outcome.

        Voluntary Leave, error recovery, and timeline endings share this entry
        point while retaining context-specific policy and presentation.
        """
        if context is exit_domain.ExitContext.VOLUNTARY:
            return self._plan_voluntary_exit(experiment, participant)
        if context is exit_domain.ExitContext.ERROR_RECOVERY:
            return self._plan_error_recovery_exit(experiment, participant)

        payment = self.decide_payment(participant, experiment=experiment)
        if payment.status == "screened_out":
            path = exit_domain.ExitPath.SCREEN_OUT
        elif payment.status == "returned":
            path = (
                exit_domain.ExitPath.RETURN_FOR_BONUS
                if payment.bonus > 0
                else exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT
            )
        else:
            path = exit_domain.ExitPath.END_SESSION
        return exit_domain.ExitPlan.create(
            context=context,
            path=path,
            payment=payment,
            currency=get_config().get("currency", "$"),
        ).mark_committed()

    def _plan_voluntary_exit(self, experiment, participant) -> exit_domain.ExitPlan:
        """Plan a participant-confirmed Leave outcome."""
        if self.gates_early_exit_on_reward() and not experiment.early_exit_allowed(
            participant
        ):
            return self._without_payment_voluntary_exit_plan(experiment, participant)
        return self._standard_voluntary_exit_plan(experiment, participant)

    def _plan_error_recovery_exit(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan recovery without applying voluntary paid-exit eligibility.

        An error page must always offer a way out, so if the recruiter cannot
        work out what it would pay (usually because reward calculation is what
        failed), it falls back to copy that quotes no amounts.
        """
        try:
            return self._standard_error_recovery_exit_plan(experiment, participant)
        except Exception:
            fallback = self._deferred_error_recovery_exit_plan(experiment, participant)
            if fallback is None:
                raise
            logger.warning(
                "Could not calculate detailed %s early-exit compensation; "
                "using recovery copy without a reward quote.",
                type(self).__name__,
                exc_info=True,
            )
            return fallback

    def _deferred_error_recovery_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan | None:
        """Plan recovery whose complete payment must be calculated later.

        Returns ``None`` for recruiters whose standard copy quotes nothing
        anyway: there is no weaker plan to fall back to, so the original
        failure stands.
        """
        return None

    def _standard_error_recovery_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan error recovery for a recruiter without PsyNet payments."""
        del experiment, participant
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.ERROR_RECOVERY,
            path=exit_domain.ExitPath.END_SESSION,
            payment=None,
            payment_state=exit_domain.PaymentState.NOT_APPLICABLE,
            currency=get_config().get("currency", "$"),
        )

    def _standard_voluntary_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan the recruiter's ordinary voluntary Leave handling.

        Default recruiters do not pay through PsyNet, so the message avoids
        payment promises. Paid recruiters override this method.
        """
        del experiment, participant
        _p = get_translator(context=True)
        confirmation = self._early_exit_confirmation(
            _p(
                "early_exit",
                "If you leave now, you will not be able to continue later. "
                "Your responses so far will still be saved.",
            ),
            path=exit_domain.ExitPath.END_SESSION,
        )
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.VOLUNTARY,
            path=exit_domain.ExitPath.END_SESSION,
            payment=None,
            payment_state=exit_domain.PaymentState.NOT_APPLICABLE,
            currency=get_config().get("currency", "$"),
            confirmation=confirmation,
        )

    def _without_payment_voluntary_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan an explicit return without payment below the threshold."""
        del experiment
        _p = get_translator(context=True)
        earned = participant.calculate_reward()
        threshold = get_config().get("min_reward_for_paid_early_exit")
        message = _p(
            "early_exit",
            "You have earned {EARNED} so far. You need at least {THRESHOLD} "
            "to leave with payment. If you leave without payment, you will "
            "not be able to continue later. Your responses so far will still "
            "be saved.",
        ).format(
            EARNED=exit_domain._format_exit_amount(earned),
            THRESHOLD=exit_domain._format_exit_amount(threshold),
        )
        path = exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.VOLUNTARY,
            path=path,
            payment=exit_domain.PaymentDecision(
                status="returned",
                platform_base=0.0,
                bonus=0.0,
            ),
            currency=get_config().get("currency", "$"),
            confirmation=self._early_exit_confirmation(message, path=path),
        )

    def _early_exit_confirmation(
        self, message: str, *, path: exit_domain.ExitPath
    ) -> exit_domain.EarlyExitConfirmation:
        """Build confirmation copy with PsyNet's shared labels."""
        _p = get_translator(context=True)
        if path is exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT:
            confirm_label = _p("early_exit", "Leave without payment")
        else:
            confirm_label = _p("early_exit", "Leave")
        return exit_domain.EarlyExitConfirmation(
            title=_p("early_exit", "Leave without finishing?"),
            message=message,
            confirm_label=confirm_label,
            cancel_label=_p("early_exit", "Cancel"),
        )

    def early_exit_allowed(self, participant) -> bool:
        """Return whether this participant may leave with the paid outcome.

        Unpaid recruiters always allow leave. Paid recruiters require the
        configured reward threshold unless a subclass (e.g. Lucid) overrides.
        """
        if not self.gates_early_exit_on_reward():
            return True
        return participant.calculate_reward() >= get_config().get(
            "min_reward_for_paid_early_exit"
        )

    def release_early_exit_without_payment(self, participant) -> TimelineLogic:
        """Tell the participant how to finish without payment."""
        _p = get_translator(context=True)
        return InfoPage(
            _p(
                "early_exit_unpaid",
                "You may close this page.",
            ),
            time_estimate=0.0,
            show_next_button=False,
        )

    def release_participant(self, experiment, participant) -> TimelineLogic:
        if exit_domain._exit_returns_without_payment(participant):
            return self.release_early_exit_without_payment(participant)
        return self.submit_assignment()

    def submit_assignment(self) -> TimelineLogic:
        # Hand off to PsyNet's exit helper rather than Dallinger's
        # ``submitAssignment``: that helper uses ``location.replace`` so the
        # finished timeline page is not left in the browser history for Back
        # to revive. What happens next depends on the recruiter. For Prolific,
        # ``approve_hit`` completes the submission server-side.
        # ``Experiment.on_recruiter_submission_complete`` then records the
        # payment decision and transfers any bonus.
        from .page import ExecuteFrontEndJS

        return ExecuteFrontEndJS("psynet.finishAndGoToExit()")

    def check_consents(self, consents):
        """
        Check that the consent elements are suitable for the recruiter.
        By default this check is skipped in ``psynet debug local``.

        Parameters
        ----------
        consents : list
            List of consent objects from the timeline
        """
        if len(consents) == 0:
            raise RuntimeError(
                "It looks like your experiment is missing a consent page. "
                "Is that right? You can resolve this check by adding a pre-prepared consent page from psynet.consent "
                "to your timeline, or a custom subclass of psynet.consent.Consent, "
                "or psynet.consent.NoConsent to skip this check entirely."
            )

    def completion_status(self, participant) -> str:
        """Return the payment-path status for this participant.

        ``returned`` and ``screened_out`` are trusted once recorded. Otherwise
        the default is ``approved`` (the platform pays the full study base).
        """
        if participant.status in ("returned", "screened_out"):
            return participant.status
        return "approved"

    def platform_base_for(self, status: str, experiment) -> float:
        """Base amount the recruitment platform pays for this payment status."""
        if status == "approved":
            return experiment.base_payment
        if status in ("returned", "screened_out"):
            return 0.0
        raise ValueError(f"Unknown payment status {status!r}")

    def total_owed(self, participant, status: str, platform_base: float) -> float:
        """Total compensation PsyNet intends the participant to receive."""
        return participant.calculate_reward()

    def decide_payment(self, participant, *, experiment) -> exit_domain.PaymentDecision:
        """Decide status, platform base, and bonus without writing or paying."""
        plan = exit_domain._committed_exit_plan(participant)
        if plan is not None and plan.payment_state is exit_domain.PaymentState.PLANNED:
            return plan.payment
        if (
            plan is not None
            and plan.path is exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT
        ):
            return exit_domain.PaymentDecision(
                status="returned",
                platform_base=0.0,
                bonus=0.0,
            )
        status = self.completion_status(participant)
        platform_base = self.platform_base_for(status, experiment)
        total_owed = self.total_owed(participant, status, platform_base)
        bonus = max(0.0, round(total_owed - platform_base, 2))
        return exit_domain.PaymentDecision(
            status=status,
            platform_base=platform_base,
            bonus=bonus,
        )

    def record_payment(
        self, participant, decision: exit_domain.PaymentDecision
    ) -> None:
        """Write the payment decision onto the participant (no money transfer)."""
        participant.status = decision.status
        participant.base_pay = decision.platform_base
        participant.base_payment = decision.platform_base

    def reward_bonus(self, participant, amount, reason):
        """Transfer a bonus. Return False if the platform rejected the transfer.

        Dallinger helpers often return ``None`` on success. ``None`` or any
        value other than ``False`` is treated as success.
        """
        _check_external_call_allowed()
        result = super().reward_bonus(participant, amount, reason)
        if result is False:
            record_bonus_attempt_detail(
                participant, "The platform pay request did not succeed."
            )
        return False if result is False else True

    def can_report_apparent_bonus(self) -> bool:
        """Whether this recruiter can poll the platform for bonuses already paid."""
        return False

    def has_external_bonus_payment(self) -> bool:
        """Whether bonuses are paid through an external recruitment platform.

        Local debug recruiters such as HotAir have no platform, so payment
        review and platform status are hidden for them.
        """
        return True

    def platform_payment_view(self, participant) -> PlatformPaymentView:
        """Return the platform's current bonus and submission status, if any."""
        return PlatformPaymentView(supported=False)

    def apparent_bonus_paid(self, participant) -> float | None:
        """Bonus the platform currently reports as paid, or ``None`` if unknown.

        A return of ``0.0`` means the platform reports no bonus yet. ``None``
        means this recruiter cannot tell, or the lookup failed. Prolific pay
        is asynchronous, so a successful POST can still look unpaid for a
        while.
        """
        view = self.platform_payment_view(participant)
        if not view.supported:
            return None
        return view.bonus

    @property
    def _recruitment_deferred_key(self) -> str:
        experiment_id = (getattr(self, "config", None) or {}).get("id", "")
        return f"psynet:{experiment_id}:recruitment_deferred"

    def _is_recruitment_deferred(self) -> bool:
        """Return whether launch skipped opening recruitment (``n <= 0``)."""
        return self.store.get(self._recruitment_deferred_key) == "1"

    def _set_recruitment_deferred(self, deferred: bool) -> None:
        """Record or clear the deferred-recruitment flag in Redis."""
        self.store.set(self._recruitment_deferred_key, "1" if deferred else "")

    def _recheck_deferred_recruitment(self) -> None:
        """Trigger recruitment if launch deferred it and participants are now needed."""
        if not self._is_recruitment_deferred():
            return
        if not (getattr(self, "config", None) or {}).get("auto_recruit"):
            return
        from .experiment import get_experiment

        experiment = get_experiment()
        if experiment.need_more_participants:
            logger.info(
                "Deferred recruitment: participants are now needed; recruiting."
            )
            self.recruit(n=1)

    def _deferred_open_recruitment_size(self, n: int) -> int:
        """Return the batch size for lazily opening deferred recruitment."""
        from .experiment import get_experiment

        try:
            experiment = get_experiment()
            size_fn = getattr(experiment, "_archive_initial_recruitment_size", None)
            if not callable(size_fn):
                return n
            sized = size_fn()
        except Exception:
            logger.warning(
                "Could not compute deferred initial recruitment size from "
                "experiment; using requested n=%i.",
                n,
                exc_info=True,
            )
            return n
        if isinstance(sized, int) and not isinstance(sized, bool):
            if sized <= 0:
                return 0
            return max(n, sized)
        return n

    def _open_deferred_recruitment(self, n: int) -> list:
        """Open recruitment lazily after launch deferred it.

        Clears the deferred flag before calling ``open_recruitment`` so a
        mid-creation failure (for example, creating a Prolific draft study and
        failing to publish due to insufficient balance) does not cause periodic
        ``run_checks`` to create duplicate studies or surveys every minute.
        """
        n_to_open = self._deferred_open_recruitment_size(n)
        if n_to_open <= 0:
            logger.info(
                "Keeping %s recruitment deferred: computed initial batch size is %i.",
                getattr(self, "nickname", type(self).__name__),
                n_to_open,
            )
            return []
        self._refresh_ad_url_from_launch_base_url()
        self._set_recruitment_deferred(False)
        try:
            return (self.open_recruitment(n=n_to_open) or {}).get("items", [])
        except Exception:
            logger.error(
                "Deferred recruitment failed while opening %s recruitment "
                "(n=%i); disabling automatic deferred retries to avoid "
                "creating duplicate studies or surveys.",
                getattr(self, "nickname", type(self).__name__),
                n_to_open,
                exc_info=True,
            )
            raise

    def _archive_explicit_quota_cap(self, experiment=None) -> int | None:
        """Return the uncapped remaining participant need for an archive redeploy.

        Returns ``None`` when not redeploying from an archive, when the
        experiment cannot be loaded, or when remaining participant need cannot
        be inferred as a positive integer.
        """
        if not _is_redeploying_from_archive():
            return None
        if experiment is None:
            from .experiment import get_experiment

            try:
                experiment = get_experiment()
            except Exception:
                logger.warning(
                    "Could not load experiment while computing archive quota "
                    "cap; leaving explicit platform quota unchanged.",
                    exc_info=True,
                )
                return None
        remaining_fn = getattr(
            experiment, "_archive_remaining_participants_needed", None
        )
        if not callable(remaining_fn):
            return None
        remaining = remaining_fn()
        if (
            not isinstance(remaining, int)
            or isinstance(remaining, bool)
            or remaining <= 0
        ):
            return None
        return remaining

    def _refresh_ad_url_from_launch_base_url(self) -> None:
        """Rebuild ``self.ad_url`` from the launch-time ``base_url`` stored in Redis.

        ``dallinger.utils.get_base_url()`` only returns the public URL inside a
        Flask request context; in background workers it falls back to
        ``http://<HOST>:5000``. Refreshing from the launch-time ``base_url``
        recorded by ``Experiment.on_launch()`` keeps deferred ``open_recruitment()``
        calls pointing at the real public deployment URL while preserving the
        recruiter's path and query parameters.
        """
        ad_url = getattr(self, "ad_url", None)
        if not ad_url:
            return
        from .redis import redis_vars

        try:
            base_url = redis_vars.get("base_url", None)
        except Exception:
            logger.warning(
                "Could not read launch-time base_url from Redis; keeping ad_url=%s.",
                ad_url,
                exc_info=True,
            )
            return
        if not isinstance(base_url, str) or not base_url.strip():
            return
        base_url = base_url.strip().rstrip("/")
        parts = urlsplit(ad_url)
        suffix = parts.path or ""
        if parts.query:
            suffix = f"{suffix}?{parts.query}"
        if parts.fragment:
            suffix = f"{suffix}#{parts.fragment}"
        self.ad_url = f"{base_url}{suffix}"


class PsyNetExitPageMixin:
    """PsyNet's final page, for recruiters that have no exit page of their own.

    Dallinger's ``exit_recruiter.html`` is the one participant-facing page that
    never picked up the participant theme, and it showed the recruiter's Python
    class name above a table of raw payment fields, including a bare ``None``
    bonus on recruiters that never pay one. It cannot be replaced by shipping a
    template of the same name, because Dallinger's ``extra_files`` mechanism
    does not overwrite templates Dallinger already provides, so PsyNet renders
    its own template instead.

    Mix this in only for recruiters that do not need a platform submission
    control. Prolific renders a separate PsyNet-themed wrapper around its
    submission behavior; Lucid redirects through its own flow.
    """

    def exit_response(self, experiment, participant):
        return render_template_with_translations(
            "psynet_exit_recruiter.html",
            participant_reference=participant.assignment_id,
            left_early=bool(getattr(participant, "early_exited", False)),
        )


class HotAirRecruiter(
    PsyNetRecruiterMixin, PsyNetExitPageMixin, dallinger.recruiters.HotAirRecruiter
):
    # Local debug recruitment pays nobody, so there is no reward to report.
    shows_reward_by_default = False
    supports_max_concurrent_participants = True

    def has_external_bonus_payment(self) -> bool:
        """HotAir does not pay through an external recruitment platform."""
        return False

    def get_status(self) -> RecruitmentStatus:
        from .experiment import get_experiment

        status = super().get_status()
        exp = get_experiment()
        status.study_status = (
            "Recruiting" if exp.need_more_participants else "Not recruiting"
        )
        return status


class PsyNetProlificRecruiterMixin(PsyNetRecruiterMixin):
    unsuccessful_code_type = PROLIFIC_UNSUCCESSFUL_CODE_TYPE
    supported_early_exit_paths = frozenset(
        {
            exit_domain.ExitPath.SCREEN_OUT,
            exit_domain.ExitPath.RETURN_FOR_BONUS,
            exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT,
        }
    )

    _warned_missing_study_id = False

    def shows_error_recovery_page(self, plan: exit_domain.ExitPlan) -> bool:
        """Prolific recovery asks the participant to submit or return."""
        return plan.context is exit_domain.ExitContext.ERROR_RECOVERY

    def verify_status_of(self, participants):
        """Sync participant statuses with Prolific, or skip if no study is recorded.

        No study ID is recorded when PsyNet did not open the study itself
        (for example with ``auto_recruit = false``, including debug runs), so
        there are no submissions to compare against. The clock runs this check
        every few seconds, so the skip is logged only once per process.
        """
        if not self.current_study_id:
            if not PsyNetProlificRecruiterMixin._warned_missing_study_id:
                PsyNetProlificRecruiterMixin._warned_missing_study_id = True
                logger.warning(
                    "Skipping Prolific participant status checks: no Prolific "
                    "study ID is recorded for this experiment."
                )
            return
        super().verify_status_of(participants)

    @property
    def unsuccessful_base_payment(self):
        """The fixed screen-out reward (in currency units) paid to unsuccessful
        participants via a Prolific completion code, or ``None`` if the feature
        is disabled via ``prolific_pay_unsuccessful = false``.

        Defaults to ``PROLIFIC_DEFAULT_UNSUCCESSFUL_BASE_PAYMENT`` (0.25);
        override with ``prolific_unsuccessful_base_payment``.
        """
        config = get_config()
        if not config.get("prolific_pay_unsuccessful", True):
            return None
        explicit = config.get("prolific_unsuccessful_base_payment", None)
        if explicit is not None:
            return explicit
        return PROLIFIC_DEFAULT_UNSUCCESSFUL_BASE_PAYMENT

    @property
    def pays_unsuccessful_participants_via_screen_out(self):
        """Whether unsuccessful (failed or errored) participants are paid
        automatically via a Prolific screen-out completion code.
        """
        return self.unsuccessful_base_payment is not None

    def plan_exit(
        self,
        experiment,
        participant,
        context: exit_domain.ExitContext,
    ) -> exit_domain.ExitPlan:
        """Plan Prolific's submission and payment outcome."""
        if context in {
            exit_domain.ExitContext.UNSUCCESSFUL,
            exit_domain.ExitContext.REJECTED_CONSENT,
        }:
            path, payment = self._prolific_exit_payment(participant)
            return exit_domain.ExitPlan.create(
                context=context,
                path=path,
                payment=payment,
                currency=get_config().get("currency", "$"),
            ).mark_committed()
        return super().plan_exit(experiment, participant, context)

    def _prolific_exit_payment(
        self, participant, earned: float | None = None
    ) -> tuple[exit_domain.ExitPath, exit_domain.PaymentDecision]:
        """Return Prolific's platform path and payment decision."""
        if earned is None:
            earned = participant.calculate_reward()
        if self.pays_unsuccessful_participants_via_screen_out:
            fixed = self.unsuccessful_base_payment
            path = exit_domain.ExitPath.SCREEN_OUT
            if self.tops_up_unsuccessful_participants:
                bonus = max(0.0, earned - fixed)
            else:
                bonus = participant.performance_reward or 0.0
        else:
            path = exit_domain.ExitPath.RETURN_FOR_BONUS
            fixed = 0.0
            bonus = earned
        return path, exit_domain.PaymentDecision(
            status=(
                "screened_out"
                if path is exit_domain.ExitPath.SCREEN_OUT
                else "returned"
            ),
            platform_base=fixed,
            bonus=bonus,
        )

    def _standard_error_recovery_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan Prolific error recovery without voluntary confirmation copy."""
        del experiment
        path, payment = self._prolific_exit_payment(participant)
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.ERROR_RECOVERY,
            path=path,
            payment=payment,
            currency=get_config().get("currency", "$"),
        )

    def _standard_voluntary_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan Prolific's voluntary Leave payment and confirmation copy."""
        del experiment
        _p = get_translator(context=True)
        earned = participant.calculate_reward()
        earned_txt = exit_domain._format_exit_amount(earned)
        path, payment = self._prolific_exit_payment(participant, earned)
        if path is exit_domain.ExitPath.SCREEN_OUT:
            fixed_txt = exit_domain._format_exit_amount(payment.platform_base)
            if self.tops_up_unsuccessful_participants:
                if payment.bonus > 0:
                    remainder_txt = exit_domain._format_exit_amount(payment.bonus)
                    message = _p(
                        "early_exit_prolific",
                        "If you leave now, you will not be able to continue "
                        "later. You will receive a fixed 'screen-out' payment of "
                        "{FIXED}. Because you have earned {EARNED} so far, a "
                        "further {REMAINDER} will be paid as a bonus. Your "
                        "responses so far will still be saved.",
                    ).format(
                        FIXED=fixed_txt,
                        EARNED=earned_txt,
                        REMAINDER=remainder_txt,
                    )
                else:
                    message = _p(
                        "early_exit_prolific",
                        "If you leave now, you will not be able to continue "
                        "later. You will receive a fixed 'screen-out' payment of "
                        "{FIXED}. Your responses so far will still be saved.",
                    ).format(FIXED=fixed_txt)
            elif payment.bonus > 0:
                performance_txt = exit_domain._format_exit_amount(payment.bonus)
                message = _p(
                    "early_exit_prolific",
                    "If you leave now, you will not be able to continue "
                    "later. You will receive a fixed 'screen-out' payment of "
                    "{FIXED} plus a performance bonus of {PERFORMANCE}. "
                    "You will not be paid for additional time. Your "
                    "responses so far will still be saved.",
                ).format(FIXED=fixed_txt, PERFORMANCE=performance_txt)
            else:
                message = _p(
                    "early_exit_prolific",
                    "If you leave now, you will not be able to continue "
                    "later. You will receive a fixed 'screen-out' payment of "
                    "{FIXED}. You will not be paid for additional time. "
                    "Your responses so far will still be saved.",
                ).format(FIXED=fixed_txt)
        else:
            message = _p(
                "early_exit_prolific",
                "If you leave now, you will not be able to continue later. "
                "You will need to return your Prolific submission. You will "
                "then be paid {EARNED} as a bonus for the work you have "
                "completed so far. Your responses so far will still be saved.",
            ).format(EARNED=earned_txt)
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.VOLUNTARY,
            path=path,
            payment=payment,
            currency=get_config().get("currency", "$"),
            confirmation=self._early_exit_confirmation(message, path=path),
        )

    def _deferred_error_recovery_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Preserve Prolific's known platform outcome for later settlement."""
        del experiment, participant
        if self.pays_unsuccessful_participants_via_screen_out:
            fixed = self.unsuccessful_base_payment
            path = exit_domain.ExitPath.SCREEN_OUT
            payment = exit_domain.PaymentDecision(
                status="screened_out",
                platform_base=fixed,
                bonus=0.0,
            )
        else:
            path = exit_domain.ExitPath.RETURN_FOR_BONUS
            payment = exit_domain.PaymentDecision(
                status="returned",
                platform_base=0.0,
                bonus=0.0,
            )

        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.ERROR_RECOVERY,
            path=path,
            payment=payment,
            payment_state=exit_domain.PaymentState.DEFERRED,
            currency=get_config().get("currency", "$"),
        )

    @staticmethod
    def _unique_id_from_request(participant) -> dict[str, str]:
        """Return ``{"unique_id": ...}`` if the current request carried it.

        The page repeats only a credential its visitor already sent, so a
        render path that never checked the visitor can't reveal it.
        """
        from flask import has_request_context, request

        if not has_request_context():
            return {}
        unique_id = request.values.get("unique_id")
        if unique_id and hmac.compare_digest(
            unique_id.encode(), participant.unique_id.encode()
        ):
            return {"unique_id": unique_id}
        return {}

    def error_page_presentation(
        self,
        *,
        participant=None,
        plan: exit_domain.ExitPlan | None = None,
        assignment_id: str | None = None,
        external_submit_url: str | None = None,
        contact_address: str | None = None,
    ) -> exit_domain.ErrorRecoveryPresentation:
        """Explain Prolific's support or payment path after an error."""
        self._check_stale_error_page_override()
        del assignment_id, external_submit_url, contact_address
        _p = get_translator(context=True)
        if participant is None:
            return exit_domain.ErrorRecoveryPresentation(
                message=self._error_recovery_body(
                    _p(
                        "prolific_error",
                        "If you had already started, message the researcher "
                        "through Prolific.",
                    ),
                    responses_saved=False,
                )
            )
        if plan is None:
            return exit_domain.ErrorRecoveryPresentation(
                message=self._error_recovery_body(
                    _p(
                        "prolific_error",
                        "Please message the researcher through Prolific and describe "
                        "what led to this error.",
                    ),
                    responses_saved=True,
                )
            )
        if plan.path is exit_domain.ExitPath.SCREEN_OUT:
            fixed = exit_domain._format_planned_payment_amount(plan, "platform_base")
            payment = _p(
                "early_exit_error_prolific",
                "We will pay you for your progress so far: you will receive "
                "{FIXED} through Prolific.",
            ).format(FIXED=fixed)
            if (
                plan.payment_state is exit_domain.PaymentState.PLANNED
                and plan.payment.bonus > 0
                and self.tops_up_unsuccessful_participants
            ):
                remainder = exit_domain._format_planned_payment_amount(plan, "bonus")
                total = exit_domain._format_exit_amount(
                    plan.payment.platform_base + plan.payment.bonus,
                    plan.currency,
                )
                payment += " " + _p(
                    "early_exit_error_prolific",
                    "We will also pay {BONUS} as a bonus, bringing your total "
                    "payment to {TOTAL}.",
                ).format(BONUS=remainder, TOTAL=total)
            elif (
                plan.payment_state is exit_domain.PaymentState.PLANNED
                and plan.payment.bonus > 0
            ):
                performance = exit_domain._format_planned_payment_amount(plan, "bonus")
                payment += " " + _p(
                    "early_exit_error_prolific",
                    "We will also pay your {BONUS} performance bonus.",
                ).format(BONUS=performance)
            elif (
                plan.payment_state is exit_domain.PaymentState.DEFERRED
                and self.tops_up_unsuccessful_participants
            ):
                payment += " " + _p(
                    "early_exit_error_prolific",
                    "Any additional amount you earned will be paid as a bonus.",
                )

            message = self._error_recovery_body(
                payment,
                responses_saved=True,
            )
            return exit_domain.ErrorRecoveryPresentation(
                message=message,
                action_instruction=_p(
                    "early_exit_error_prolific",
                    "Select Submit to Prolific to complete your submission.",
                ),
                failure_message=self._submission_failure_copy(),
                button_label=_p("early_exit_error_prolific", "Submit to Prolific"),
                action_post_url="/prolific-submission-listener",
                action_post_data={
                    "assignmentId": participant.assignment_id,
                    "participantId": str(participant.id),
                    **self._unique_id_from_request(participant),
                },
            )

        if plan.path is exit_domain.ExitPath.RETURN_FOR_BONUS:
            if plan.payment_state is exit_domain.PaymentState.PLANNED:
                payment = _p(
                    "early_exit_error_prolific",
                    "To receive {EARNED} for the work you completed, you will "
                    "need to return your submission on Prolific.",
                ).format(
                    EARNED=exit_domain._format_planned_payment_amount(plan, "bonus")
                )
            else:
                payment = _p(
                    "early_exit_error_prolific",
                    "To receive payment for the work you completed, you will "
                    "need to return your submission on Prolific.",
                )
            next_step = _p(
                "early_exit_error_prolific",
                "Select Continue to payment instructions to complete these steps.",
            )
            return exit_domain.ErrorRecoveryPresentation(
                message=self._error_recovery_body(
                    payment,
                    responses_saved=True,
                ),
                action_instruction=next_step,
                failure_message=_p(
                    "early_exit_error_prolific",
                    "We could not open the payment instructions. Please try again. "
                    "If this keeps happening, message the researcher through "
                    "Prolific.",
                ),
                button_label=_p(
                    "early_exit_error_prolific",
                    "Continue to payment instructions",
                ),
            )

        return super().error_page_presentation(
            participant=participant,
            plan=plan,
        )

    def release_early_exit_without_payment(self, participant) -> TimelineLogic:
        """Ask the participant to return the Prolific submission without pay."""
        _p = get_translator(context=True)
        return InfoPage(
            _p(
                "early_exit_unpaid_prolific",
                "Your responses so far have been saved. Please return your submission "
                "on Prolific. You will not receive payment. You may close this "
                "page.",
            ),
            time_estimate=0.0,
            show_next_button=False,
        )

    def completion_status(self, participant) -> str:
        """Return the payment-path status for this Prolific participant.

        ``returned`` is trusted once the return-for-bonus flow has recorded it.
        If an exit completion code was issued, that snapshot is preferred over
        the current ``failed`` flag, so a later fail cannot reclassify a
        participant who already left with the auto-approving code.
        """
        if participant.status == "returned":
            return "returned"
        issued = getattr(participant, "issued_completion_code_type", None)
        if issued == self.unsuccessful_code_type:
            return "screened_out"
        if issued:
            return super().completion_status(participant)
        plan = exit_domain._committed_exit_plan(participant)
        if plan is not None and plan.path is exit_domain.ExitPath.SCREEN_OUT:
            return "screened_out"
        if exit_domain._exit_returns_without_payment(participant):
            return "returned"
        if participant.failed and self.pays_unsuccessful_participants_via_screen_out:
            return "screened_out"
        return super().completion_status(participant)

    def decide_payment(self, participant, *, experiment) -> exit_domain.PaymentDecision:
        """Use the committed plan's payment decision when it is complete."""
        plan = exit_domain._committed_exit_plan(participant)
        if (
            plan is not None
            and plan.payment_state is exit_domain.PaymentState.DEFERRED
            and plan.path is exit_domain.ExitPath.SCREEN_OUT
        ):
            platform_base = plan.payment.platform_base
            total_owed = self.total_owed(participant, "screened_out", platform_base)
            return exit_domain.PaymentDecision(
                status="screened_out",
                platform_base=platform_base,
                bonus=max(0.0, round(total_owed - platform_base, 2)),
            )
        if (
            plan is not None
            and plan.payment_state is exit_domain.PaymentState.DEFERRED
            and plan.path is exit_domain.ExitPath.RETURN_FOR_BONUS
        ):
            return exit_domain.PaymentDecision(
                status="returned",
                platform_base=0.0,
                bonus=max(0.0, round(participant.calculate_reward(), 2)),
            )
        return super().decide_payment(participant, experiment=experiment)

    def platform_base_for(self, status: str, experiment) -> float:
        """Base amount Prolific pays for this payment status."""
        if status == "screened_out":
            payment = self.unsuccessful_base_payment
            if payment is None:
                raise RuntimeError(
                    "Cannot record a screened_out payment while "
                    "`prolific_pay_unsuccessful` is disabled."
                )
            return payment
        return super().platform_base_for(status, experiment)

    def total_owed(self, participant, status: str, platform_base: float) -> float:
        """Total compensation for this Prolific participant.

        When screen-out top-up is disabled, time rewards are forfeited and
        only the fixed screen-out amount plus any performance reward is owed.
        """
        if status == "screened_out" and not self.tops_up_unsuccessful_participants:
            return round(platform_base + (participant.performance_reward or 0.0), 2)
        return super().total_owed(participant, status, platform_base)

    @property
    def screen_out_slots(self):
        """The maximum number of screen-out payments Prolific will make before
        pausing the study (see the ``prolific_screen_out_slots`` config parameter).

        Must be set explicitly: deploy-time validation
        (``check_screen_out_config``) requires it whenever screen-out payment
        is enabled, and there is no silent runtime default.
        """
        config = get_config()
        slots = config.get("prolific_screen_out_slots", None)
        if slots is None:
            raise ValueError(
                "`prolific_screen_out_slots` must be set when paying "
                "unsuccessful Prolific participants via screen-out. "
                "Set it explicitly (a common choice is 10x "
                "`initial_recruitment_size`), or set "
                "`prolific_pay_unsuccessful = false` to disable automatic "
                "screen-out payment."
            )
        return slots

    @property
    def completion_codes_and_actions(self) -> list[dict]:
        """Add researcher-actor DEFAULT and, when enabled, researcher-actor UNSUCCESSFUL."""
        codes = super().completion_codes_and_actions
        experiment_id = get_config().get("id")
        codes.append(
            {
                "code": alphanumeric_code(
                    PROLIFIC_DEFAULT_RESEARCHER_CODE_TYPE + experiment_id
                ),
                "code_type": PROLIFIC_DEFAULT_RESEARCHER_CODE_TYPE,
                "actor": "researcher",
                "actions": [{"action": "AUTOMATICALLY_APPROVE"}],
            }
        )
        if not self.pays_unsuccessful_participants_via_screen_out:
            return codes
        for code in codes:
            for action in code.get("actions", []):
                if action.get("action") == PROLIFIC_SCREEN_OUT_ACTION:
                    raise RuntimeError(
                        "Prolific only supports one completion code with a "
                        f"{PROLIFIC_SCREEN_OUT_ACTION} action per study. "
                        f"Please remove this action from the completion code "
                        f"'{code['code_type']}' in `prolific_completion_config`, "
                        "or set `prolific_pay_unsuccessful = false` to disable "
                        "automatic screen-out payment."
                    )
        codes.append(
            {
                "code": alphanumeric_code(self.unsuccessful_code_type + experiment_id),
                "code_type": self.unsuccessful_code_type,
                "actor": "researcher",
                "actions": [
                    {
                        "action": PROLIFIC_SCREEN_OUT_ACTION,
                        # Prolific expects subcurrency units (pence/cents),
                        # whereas unsuccessful_base_payment is in currency
                        # units (pounds/dollars).
                        "fixed_screen_out_reward": int(
                            round(self.unsuccessful_base_payment * 100)
                        ),
                        "slots": self.screen_out_slots,
                    }
                ],
            }
        )
        return codes

    def exit_code_type(self, participant):
        """Return the completion-code type issued at local submit.

        Unsuccessful participants get the UNSUCCESSFUL code, which triggers
        Prolific's fixed screen-out payment. ``None`` selects the recruiter's
        default (auto-approving) code. The issued type is stored for later
        payment and for the researcher-actor ``COMPLETE`` call; participants
        are not sent to a completion-code URL.
        """
        issued = getattr(participant, "issued_completion_code_type", None)
        if issued == self.unsuccessful_code_type:
            return self.unsuccessful_code_type
        if issued:
            return None
        plan = exit_domain._committed_exit_plan(participant)
        if plan is not None and plan.path is exit_domain.ExitPath.SCREEN_OUT:
            return self.unsuccessful_code_type
        if exit_domain._exit_returns_without_payment(participant):
            return None
        if participant.failed and self.pays_unsuccessful_participants_via_screen_out:
            return self.unsuccessful_code_type
        return None

    @property
    def tops_up_unsuccessful_participants(self) -> bool:
        """Whether participants paid via the screen-out completion code are
        topped up to their full accumulated reward with a bonus (see the
        ``prolific_unsuccessful_topup`` config parameter). When disabled,
        only performance rewards are paid on top of the fixed payment.
        """
        return bool(get_config().get("prolific_unsuccessful_topup", True))

    @staticmethod
    def check_screen_out_config(config):
        """Deploy-time validation of the Prolific screen-out payment feature.

        Only applies when deploying with a Prolific recruiter and the feature
        is enabled (``prolific_pay_unsuccessful``, on by default). Validates
        the (explicit or default) fixed reward against ``base_payment`` and
        requires ``prolific_screen_out_slots`` to be set explicitly, since it
        caps the study's worst-case screen-out spend.
        """
        if config.get("recruiter", None) not in ("prolific", "devprolific"):
            return
        if not config.get("prolific_pay_unsuccessful", True):
            return
        base_payment = config.get("base_payment")
        unsuccessful = config.get("prolific_unsuccessful_base_payment", None)
        if unsuccessful is None:
            unsuccessful = PROLIFIC_DEFAULT_UNSUCCESSFUL_BASE_PAYMENT
        if not 0 < unsuccessful < base_payment:
            raise ValueError(
                f"`prolific_unsuccessful_base_payment` ({unsuccessful}) must be "
                f"positive and less than `base_payment` ({base_payment}); "
                "Prolific requires the fixed screen-out reward to be less than "
                "the study reward. Alternatively, set "
                "`prolific_pay_unsuccessful = false` to disable automatic "
                "screen-out payment."
            )
        if config.get("prolific_screen_out_slots", None) is None:
            raise ValueError(
                "Prolific studies that pay unsuccessful participants via "
                "screen-out (the default) must set `prolific_screen_out_slots` "
                "explicitly. This caps the number of automatic screen-out "
                "payments and thereby the worst-case extra spend (slots x "
                "`prolific_unsuccessful_base_payment`); note that a study whose "
                "participants are mostly screened out keeps recruiting until "
                "these slots are exhausted. A common choice is 10x "
                "`initial_recruitment_size`. Alternatively, set "
                "`prolific_pay_unsuccessful = false` to disable automatic "
                "screen-out payment."
            )

    def issue_unsuccessful_completion_code(self, participant) -> bool:
        """Record that this failed participant is leaving with the screen-out code.

        Called from submission-complete (the error-page Submit button POSTs
        ``/prolific-submission-listener``, which enqueues that handler).
        Rendering the error page must not write this field: viewing the page
        without submitting would otherwise classify later payment as
        ``screened_out``. First issuance wins: a different already-issued
        code is left alone.

        Returns True if the unsuccessful code is now recorded.
        """
        if not self.pays_unsuccessful_participants_via_screen_out:
            return False
        if getattr(participant, "complete", False):
            return False
        if not getattr(participant, "failed", False):
            return False
        already_issued = getattr(participant, "issued_completion_code_type", None)
        if already_issued not in (None, self.unsuccessful_code_type):
            return False
        participant.issued_completion_code_type = self.unsuccessful_code_type
        return True

    def exit_response(self, experiment, participant) -> str:
        """Stay on a PsyNet page; stamp the issued completion code.

        After Submit, reload this route so the confirmation is a new document
        rather than a rewrite of the submit heading.
        """
        if hasattr(experiment, "recruiter_exit_info"):
            experiment.recruiter_exit_info(participant)
        return self.render_submission_page(participant)

    def render_submission_page(self, participant) -> str:
        """Render the Submit/confirmation document without writing payment state.

        ``RecordedSubmissionPage`` calls this from the read-only timeline
        render, where the submission handler has already stamped the
        completion code.
        """
        recorded = self._submission_already_recorded(participant)
        heading, body = self._recorded_submission_copy()
        return render_template_with_translations(
            "exit_recruiter_prolific_submitted.html",
            assignment_id=participant.assignment_id,
            participant_id=participant.id,
            unique_id=participant.unique_id,
            submission_recorded=recorded,
            confirmation_heading=heading,
            confirmation_body=body,
            failure_message=self._submission_failure_copy(),
        )

    def _submission_already_recorded(self, participant) -> bool:
        """Return whether Prolific Submit has already posted the listener."""
        return getattr(participant, "status", None) in {
            "submitted",
            "approved",
            "screened_out",
        }

    def _recorded_submission_copy(self) -> tuple[str, str]:
        """Return the confirmation heading and body after Prolific Submit."""
        _p = get_translator(context=True)
        return (
            _p(
                "early_exit_error_prolific",
                "Your submission has been sent to Prolific.",
            ),
            _p(
                "early_exit_error_prolific",
                "You may close this page.",
            ),
        )

    def _submission_failure_copy(self) -> str:
        """Return copy when Prolific Submit cannot be sent."""
        _p = get_translator(context=True)
        return _p(
            "early_exit_error_prolific",
            "We could not send your submission to Prolific. Please try again. "
            "If this keeps happening, message the researcher through Prolific.",
        )

    def confirm_recorded_submission(self, participant) -> TimelineLogic:
        """Show that Prolific submission is finished; do not ask again."""
        del participant
        from .end import RecordedSubmissionPage

        return RecordedSubmissionPage()

    def release_participant(
        self, experiment, participant: Participant
    ) -> TimelineLogic:
        plan = exit_domain._committed_exit_plan(participant)
        if plan is not None:
            if plan.path is exit_domain.ExitPath.RETURN_WITHOUT_PAYMENT:
                return self.release_early_exit_without_payment(participant)
            if plan.path is exit_domain.ExitPath.RETURN_FOR_BONUS:
                return self.request_return_for_bonus(participant)
            if plan.path is exit_domain.ExitPath.SCREEN_OUT:
                # Submit posts the Prolific listener after executePlan advances
                # the cursor. That first advance still sees status ``working``.
                # The later ``GET /timeline`` resolves this method again.
                if self._submission_already_recorded(participant):
                    return self.confirm_recorded_submission(participant)
                return self.submit_assignment()
        if (
            participant.failed
            and not self.pays_unsuccessful_participants_via_screen_out
        ):
            # Legacy fallback: no completion code pays this participant, so
            # ask them to return the submission and pay them via bonus.
            return self.request_return_for_bonus(participant)
        # Everyone else submits normally; the completion code chosen by
        # exit_code_type determines approval vs. screen-out payment.
        return self.submit_assignment()

    @contextmanager
    def _cap_prolific_recruitment_config_for_archive(self):
        """Cap explicit ``total_available_places`` to remaining need on archive redeploys."""
        config = getattr(self, "config", None)
        if config is None:
            yield
            return

        raw = config.get("prolific_recruitment_config", None)
        if not raw:
            yield
            return

        try:
            parsed = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError):
            yield
            return

        if not isinstance(parsed, dict):
            yield
            return

        explicit_places = parsed.get("total_available_places")
        if (
            not isinstance(explicit_places, (int, float))
            or isinstance(explicit_places, bool)
            or not isfinite(explicit_places)
        ):
            yield
            return

        cap = self._archive_explicit_quota_cap()
        if cap is None or explicit_places <= cap:
            yield
            return

        capped_raw = json.dumps({**parsed, "total_available_places": cap})
        logger.warning(
            "Redeploying from archive: capping explicit "
            "prolific_recruitment_config['total_available_places'] from %s to %i.",
            explicit_places,
            cap,
        )

        if hasattr(config, "override"):
            with config.override(
                {"prolific_recruitment_config": capped_raw}, strict=True
            ):
                yield
        elif hasattr(config, "set"):
            config.set("prolific_recruitment_config", capped_raw)
            try:
                yield
            finally:
                config.set("prolific_recruitment_config", raw)
        else:
            config["prolific_recruitment_config"] = capped_raw
            try:
                yield
            finally:
                config["prolific_recruitment_config"] = raw

    def open_recruitment(self, n: int = 1) -> dict:
        """Create the Prolific study, adding guidance when creation fails
        while screen-out payment is enabled.

        Prolific's FIXED_SCREEN_OUT_PAYMENT action is documented as
        workspace-gated, and screen-out payment is enabled by default in
        PsyNet, so a workspace lacking the gate would fail here with an
        otherwise cryptic Prolific error.
        """
        if n <= 0:
            logger.info(
                "Skipping Prolific recruitment: no new participants required (n=%i).",
                n,
            )
            self._set_recruitment_deferred(True)
            return _zero_recruitment_response()
        try:
            with self._cap_prolific_recruitment_config_for_archive():
                response = super().open_recruitment(n=n)
        except ProlificServiceException:
            if self.pays_unsuccessful_participants_via_screen_out:
                logger.error(
                    "Study creation failed while screen-out payment was "
                    "enabled (the default). If the error concerns completion "
                    "codes or the %s action, your Prolific workspace may not "
                    "support screen-out payments; set "
                    "`prolific_pay_unsuccessful = false` to disable them.",
                    PROLIFIC_SCREEN_OUT_ACTION,
                )
            raise
        self._set_recruitment_deferred(False)
        return response

    def recruit(self, n: int = 1):
        """Recruit ``n`` new participants, opening a study if recruitment was deferred."""
        if n <= 0:
            return []
        if not self.config.get("auto_recruit"):
            logger.debug("auto_recruit is False: recruitment suppressed")
            return
        if not self.is_in_progress:
            if not self._is_recruitment_deferred():
                logger.warning(
                    "Skipping Prolific recruitment: no study is in progress and "
                    "recruitment was not deferred."
                )
                return []
            return self._open_deferred_recruitment(n=n)
        return super().recruit(n=n)

    def approve_hit(self, assignment_id: str):
        """COMPLETE an ACTIVE/TIMED-OUT row, or Approve one already AWAITING REVIEW."""
        _check_external_call_allowed()
        participant = latest_participant_for_assignment(assignment_id)
        if (
            participant is None
            or participant.status == "returned"
            or bonus_transfer_already_claimed(participant)
        ):
            logger.info(
                "Skipping Prolific completion for assignment %s.", assignment_id
            )
            return True
        outcome, _status = self._settle_prolific_submission(participant, assignment_id)
        # "unpayable" (returned/rejected) and "no_code" cannot succeed later,
        # but reporting them as unpaid flags the participant so the retry
        # sweep stops with a reason and notifies the researcher, instead of
        # leaving a base that looks paid but never will be.
        return outcome not in ("failed", "unpayable", "no_code")

    def _settle_prolific_submission(self, participant, assignment_id: str):
        """Act on the live Prolific row.

        Return ``(outcome, status)`` where outcome is one of ``paid``,
        ``unpayable`` (returned/rejected: Prolific will never pay),
        ``no_code`` (no researcher-actor completion code exists for this
        participant, so COMPLETE can never be sent), ``failed`` (worth
        retrying), or ``skipped`` (a status PsyNet does not act on).
        """
        status = self._live_submission_status(assignment_id)
        if status in PROLIFIC_PAID_SUBMISSION_STATUSES:
            return "paid", status
        if status in PROLIFIC_UNPAYABLE_SUBMISSION_STATUSES:
            return "unpayable", status
        if status == "AWAITING REVIEW":
            result = super().approve_hit(assignment_id)
            paid = result is not None and result is not False
            return ("paid" if paid else "failed"), status
        if status in PROLIFIC_COMPLETABLE_SUBMISSION_STATUSES:
            code_type = self._researcher_code_type_for(participant)
            code = self.completion_code_map.get(code_type) if code_type else None
            if not code:
                logger.warning(
                    "No researcher-actor completion code is available to "
                    "complete Prolific submission %s for participant %s "
                    "(issued code type %s; is `prolific_pay_unsuccessful` "
                    "disabled?).",
                    assignment_id,
                    participant.id,
                    getattr(participant, "issued_completion_code_type", None),
                )
                return "no_code", status
            return (
                "paid"
                if self._complete_prolific_submission(
                    participant, assignment_id, code_type, code
                )
                else "failed",
                status,
            )
        if status is None:
            return "failed", status
        return "skipped", status

    def _live_submission_status(self, assignment_id: str) -> str | None:
        """Read status via the quiet GET so the dev recruiter can stub this."""
        submission = _fetch_prolific_submission(self.prolificservice, assignment_id)
        return None if submission is None else submission.get("status")

    def _complete_prolific_submission(
        self, participant, assignment_id: str, code_type: str, code: str
    ) -> bool:
        """POST COMPLETE with the given researcher-actor code."""
        try:
            self.prolificservice._req(
                method="POST",
                endpoint=f"/submissions/{assignment_id}/transition/",
                json={"action": "COMPLETE", "completion_code": code},
            )
        except ProlificServiceException as ex:
            handle_recruitment_error(ex)
            return False
        logger.info(
            "Completed Prolific submission %s for participant %s with %s.",
            assignment_id,
            participant.id,
            code_type,
        )
        return True

    def _researcher_code_type_for(self, participant) -> str | None:
        """UNSUCCESSFUL for screened-out / failed issuances, else DEFAULT_RESEARCHER."""
        issued = getattr(participant, "issued_completion_code_type", None)
        failed = bool(getattr(participant, "failed", False))
        status = getattr(participant, "status", None)
        if issued == self.unsuccessful_code_type or status == "screened_out":
            return (
                self.unsuccessful_code_type
                if self.pays_unsuccessful_participants_via_screen_out
                else None
            )
        if issued in (self.default_code_type, PROLIFIC_DEFAULT_RESEARCHER_CODE_TYPE):
            return PROLIFIC_DEFAULT_RESEARCHER_CODE_TYPE
        if failed:
            return (
                self.unsuccessful_code_type
                if self.pays_unsuccessful_participants_via_screen_out
                else None
            )
        if issued is None:
            return PROLIFIC_DEFAULT_RESEARCHER_CODE_TYPE
        return None

    def _notify_complete_failed(self, participant, assignment_id, extra=""):
        from .experiment import get_experiment

        message = (
            f"PsyNet could not complete Prolific submission {assignment_id} "
            f"for participant {participant.id}. Please approve or screen out "
            f"the row on Prolific.{extra}"
        )
        logger.warning(message)
        get_experiment().notifier.notify(message)

    def run_checks(self):
        self.retry_unpaid_platform_bases()
        if not self.is_in_progress:
            self._recheck_deferred_recruitment()

    def retry_unpaid_platform_bases(self) -> None:
        """Retry COMPLETE/Approve for participants whose study base is still unpaid."""
        for participant in Participant.needing_platform_base_retry(
            max_attempts=PROLIFIC_PLATFORM_BASE_RETRY_LIMIT
        ):
            self._retry_unpaid_platform_base(participant)

    def _retry_unpaid_platform_base(self, participant) -> None:
        assignment_id = participant.assignment_id
        outcome, status = self._settle_prolific_submission(participant, assignment_id)
        if outcome == "paid":
            clear_platform_base_unpaid(participant)
            return
        if outcome == "unpayable":
            extra = f" Status is {status}, which Prolific will not pay."
            stop_platform_base_retries(
                participant,
                (
                    f"PsyNet could not get Prolific to pay the study base for "
                    f"participant {participant.id}.{extra} Please settle the "
                    f"row on Prolific if this person is still owed."
                ),
                attempts=PROLIFIC_PLATFORM_BASE_RETRY_LIMIT,
            )
            self._notify_complete_failed(participant, assignment_id, extra=extra)
            return
        if outcome == "no_code":
            extra = (
                " No researcher-actor completion code exists for this "
                "participant, so PsyNet cannot complete the submission."
            )
            stop_platform_base_retries(
                participant,
                (
                    f"PsyNet could not get Prolific to pay the study base for "
                    f"participant {participant.id}.{extra} Please settle the "
                    f"row on Prolific if this person is still owed."
                ),
                attempts=PROLIFIC_PLATFORM_BASE_RETRY_LIMIT,
            )
            self._notify_complete_failed(participant, assignment_id, extra=extra)
            return
        if status == "AWAITING REVIEW":
            extra = " Approve of an AWAITING REVIEW row failed."
        elif status in PROLIFIC_COMPLETABLE_SUBMISSION_STATUSES:
            extra = " COMPLETE was refused again."
        elif status is None:
            extra = " PsyNet could not read the submission status."
        else:
            extra = f" Status is {status}, which PsyNet will not complete."
        self._record_platform_base_retry_failure(participant, extra=extra)

    def _record_platform_base_retry_failure(self, participant, extra="") -> None:
        attempts = record_platform_base_retry(participant)
        if attempts < PROLIFIC_PLATFORM_BASE_RETRY_LIMIT:
            return
        stop_platform_base_retries(
            participant,
            (
                f"PsyNet could not get Prolific to pay the study base for "
                f"participant {participant.id} after {attempts} attempts."
                f"{extra} Please approve or screen out the row on Prolific."
            ),
            attempts=attempts,
        )
        self._notify_complete_failed(
            participant, participant.assignment_id, extra=extra
        )

    def reward_bonus(self, participant, amount, reason):
        """Pay a Prolific bonus. Return False if Prolific rejected the transfer."""
        _check_external_call_allowed()
        try:
            self.prolificservice.pay_session_bonus(
                study_id=self.current_study_id,
                worker_id=participant.worker_id,
                amount=amount,
            )
        except ProlificServiceException as ex:
            handle_recruitment_error(ex)
            record_bonus_attempt_detail(participant, str(ex))
            return False
        return True

    def can_report_apparent_bonus(self) -> bool:
        """Prolific submissions expose ``bonus_payments`` on GET."""
        return True

    def platform_payment_view(self, participant) -> PlatformPaymentView:
        """Read Prolific submission status and ``bonus_payments``.

        Uses Dallinger's ``get_participant_submission(..., translate=False)`` so
        ``bonus_payments`` are kept and a miss is not a recruitment error.
        Pay is asynchronous, so bonus can lag a POST.

        For participants paid via the screen-out completion code, the fixed
        screen-out reward is excluded from ``bonus``, so the reported figure
        is comparable to PsyNet's own top-up bonus (see
        ``_without_screen_out_reward``).
        """
        assignment_id = getattr(participant, "assignment_id", None)
        if not assignment_id:
            return PlatformPaymentView(supported=True)
        response = _fetch_prolific_submission(self.prolificservice, assignment_id)
        if not response:
            return PlatformPaymentView(supported=True)
        bonus_payments = self._without_screen_out_reward(
            participant, response.get("bonus_payments")
        )
        return PlatformPaymentView(
            supported=True,
            bonus=_bonus_payments_total(bonus_payments),
            submission_status=response.get("status"),
        )

    def _without_screen_out_reward(self, participant, bonus_payments):
        """Drop the fixed screen-out reward from Prolific's ``bonus_payments``.

        Prolific reports the fixed screen-out reward as an entry in
        ``bonus_payments`` alongside PsyNet's top-up bonus (verified live:
        ``[20, 30]`` for a 20p screen-out reward plus a 30p top-up). PsyNet
        accounts for the fixed reward as the platform base payment, so it
        must not be mistaken for PsyNet's top-up when the dashboard decides
        how much of a reviewed bonus is still unpaid — otherwise a failed
        top-up would be under-posted (or skipped entirely) because the fixed
        reward looked like money PsyNet had already sent.

        Only one entry matching the fixed reward is removed. If the top-up
        happens to equal the fixed reward, the match is still treated as the
        fixed reward: it is paid automatically by Prolific at screen-out, so
        it is the entry most likely to be present, and erring this way leads
        at worst to a human-gated repeat POST rather than a silent underpay.
        """
        if not bonus_payments:
            return bonus_payments
        issued = getattr(participant, "issued_completion_code_type", None)
        paid_via_screen_out = (
            participant.status == "screened_out"
            or issued == self.unsuccessful_code_type
        )
        if not paid_via_screen_out:
            return bonus_payments
        fixed_reward = self.unsuccessful_base_payment
        if fixed_reward is None:
            # Screen-out payment has since been disabled; the recorded
            # platform base is the best remaining estimate of the fixed
            # reward that was configured when this participant was paid.
            fixed_reward = getattr(participant, "base_payment", None)
        if not fixed_reward:
            return bonus_payments
        return _without_matching_bonus_entry(bonus_payments, fixed_reward)

    def request_return_for_bonus(self, participant) -> TimelineLogic:
        """Ask the participant to return their Prolific submission and pay
        them via bonus (or, if returns are disabled, ask them to message the
        experimenter). Used for failed participants who are not covered by
        the screen-out completion code.
        """
        return PageMaker(self._request_return_for_bonus, time_estimate=0.0)

    def assignment_returned_logic(self) -> TimelineLogic:
        """Create the TimelineLogic for checking assignment return status."""
        _p = get_translator(context=True)

        return join(
            CodeBlock(
                lambda participant: participant.var.set("assignment_returned", False)
            ),
            InfoPage(
                _p(
                    "return_assignment_instructions",
                    "Please return your submission via the Prolific interface and click Next. "
                    "We will then automatically pay you a bonus.",
                ),
                time_estimate=0.5,
            ),
            while_loop(
                condition=lambda participant: not participant.var.assignment_returned,
                logic=join(
                    AsyncCodeBlock(
                        self.check_assignment_return_status,
                        wait=True,
                        expected_wait=5.0,
                        check_interval=1.0,
                        cpu_heavy=False,
                    ),
                    conditional(
                        condition=lambda participant: (
                            participant.var.assignment_returned
                        ),
                        logic_if_true=join(
                            AsyncCodeBlock(
                                self.reward_and_set_bonus,
                                wait=True,
                                expected_wait=5.0,
                                check_interval=1.0,
                                max_wait_time=RETURN_FOR_BONUS_PAYMENT_MAX_WAIT,
                                on_timeout=self._notify_return_for_bonus_payment_timeout,
                                cpu_heavy=False,
                            ),
                            conditional(
                                condition=self._return_for_bonus_credited,
                                logic_if_true=InfoPage(
                                    _p(
                                        "return_for_bonus_completed",
                                        "That worked. You have been credited for the time you spent. "
                                        "Thank you for taking part. You may close this page.",
                                    ),
                                    show_next_button=False,
                                    time_estimate=0.0,
                                ),
                                logic_if_false=InfoPage(
                                    _p(
                                        "return_for_bonus_payment_failed",
                                        "Your return was recorded, but we could not complete the bonus payment automatically. "
                                        "The researcher has been notified and will arrange payment. "
                                        "You may close this page.",
                                    ),
                                    show_next_button=False,
                                    time_estimate=0.0,
                                ),
                            ),
                        ),
                        logic_if_false=InfoPage(
                            _p(
                                "assignment_return_retry",
                                "That didn't work. Are you sure you returned the submission? "
                                "Return it on Prolific, then click Next.",
                            ),
                            time_estimate=0.5,
                        ),
                    ),
                ),
                expected_repetitions=1,
                label="wait_for_assignment_return",
            ),
        )

    def return_for_bonus_logic(self, enable_return_for_bonus) -> TimelineLogic:
        """Return-on-Prolific instructions, without a second intro page."""
        if not enable_return_for_bonus:
            return None
        return self.assignment_returned_logic()

    def return_and_message_experimenter_logic(self) -> TimelineLogic:
        """Ask them to return on Prolific and message the researcher."""
        _p = get_translator(context=True)

        return InfoPage(
            _p(
                "screen_out_return_and_message_experimenter",
                "To receive payment for the time you spent, return your "
                "submission on Prolific and message the researcher there. "
                "They will review your case and arrange payment if it is due. "
                "You may close this page.",
            ),
            show_next_button=False,
            time_estimate=0.5,
        )

    def _request_return_for_bonus(self, participant) -> TimelineLogic:
        del participant
        if get_config().get("prolific_enable_return_for_bonus"):
            return self.assignment_returned_logic()
        return self.return_and_message_experimenter_logic()

    @staticmethod
    def check_assignment_return_status(participant) -> bool:
        """Check and update the participant's assignment return status via API call.

        Returns:
            bool: True if assignment is returned, False otherwise
        """
        from psynet.experiment import get_experiment

        experiment = get_experiment()
        recruiter = experiment.recruiter
        logger.info(
            f"Checking Prolific submission status for assignment {participant.assignment_id}"
        )
        try:
            submission = recruiter.prolificservice.get_participant_submission(
                participant.assignment_id
            )
        except ProlificServiceException as error:
            if not _prolific_lookup_error_is_retriable(error):
                logger.error(
                    "Could not check Prolific submission status for assignment %s "
                    "because Prolific returned a non-retriable lookup error "
                    "with status %s.",
                    participant.assignment_id,
                    _prolific_error_status(error),
                    exc_info=True,
                )
                raise
            logger.warning(
                "Could not check Prolific submission status for assignment %s. "
                "Treating the assignment as not returned yet.",
                participant.assignment_id,
                exc_info=True,
            )
            participant.var.assignment_returned = False
            return False
        logger.info(
            f"Received Prolific submission response for assignment {participant.assignment_id}: {submission}"
        )
        is_returned = submission and submission.get("status") == "RETURNED"
        participant.var.assignment_returned = is_returned
        if is_returned:
            participant.status = "returned"
        return is_returned

    @staticmethod
    def _return_for_bonus_credited(participant) -> bool:
        """True when the return-for-bonus path finished paying or capping."""
        return participant.bonus_status in (
            BONUS_STATUS_SUCCESS,
            BONUS_STATUS_CAPPED,
        )

    @staticmethod
    def reward_and_set_bonus(participant):
        """Pay a returned participant from the same decision/record/pay path."""
        from psynet.experiment import get_experiment

        experiment = get_experiment()
        decision = experiment.decide_and_record_payment(participant)
        experiment.pay_decided_bonus(
            participant,
            decision,
            reason="Partial payment for incomplete participation",
        )

    @staticmethod
    def _notify_return_for_bonus_payment_timeout(participant):
        """Tell the researcher that a return-for-bonus payment has not finished."""
        _alert_researcher(
            f"The return-for-bonus payment for participant {participant.id} "
            f"(assignment {participant.assignment_id}, worker "
            f"{participant.worker_id}) did not finish within "
            f"{RETURN_FOR_BONUS_PAYMENT_MAX_WAIT:.0f} seconds, so the worker "
            "queue may be stalled. The participant was told that you will "
            "arrange payment. PsyNet still pays them if the queued job runs; "
            "check the participant on the Participants dashboard, and pay "
            "them through Prolific if no payment is recorded."
        )

    def check_for_returned_assignment(self, participant) -> bool:
        """Check if the participant has returned the assignment."""
        try:
            return participant.var.assignment_returned
        except KeyError:
            return False


class ProlificRecruiter(
    PsyNetProlificRecruiterMixin, dallinger.recruiters.ProlificRecruiter
):
    def open_recruitment(self, n: int = 1) -> dict:
        response = super().open_recruitment(n)
        if not self.current_study_id:
            return response

        from .experiment import get_experiment

        exp = get_experiment()
        study_details = exp.notifier.url(
            exp.notifier.bold("Study details"),
            f"https://app.prolific.com/researcher/workspaces/studies/{self.current_study_id}",
        )
        submissions = exp.notifier.url(
            exp.notifier.bold("Submissions"),
            f"https://app.prolific.com/researcher/workspaces/studies/{self.current_study_id}/submissions",
        )
        msg = f"Prolific:\n- {study_details}\n- {submissions}"
        exp.notifier.notify(msg)
        return response

    def run_checks(self):
        had_study = self.is_in_progress
        super().run_checks()
        if not had_study or not self.current_study_id:
            return
        logger.info("Polling Prolific API to check for unread messages")
        unread_messages = self.prolificservice.get_unread_messages()
        relevant_messages = []
        for message in unread_messages:
            message_data = message.get("data", {})
            study_id = (
                message_data.get("study_id") if isinstance(message_data, dict) else None
            )
            if study_id and study_id == self.current_study_id:
                message_hash = self._prolific_message_hash(message)
                from psynet.redis import redis_vars

                if redis_vars.get(message_hash, None) is None:
                    redis_vars.set(message_hash, "seen")
                    relevant_messages.append(message)

        if len(relevant_messages) > 0:
            from .experiment import get_experiment

            exp = get_experiment()
            messages = [f"Found {len(relevant_messages)} unread messages"]
            for message in relevant_messages:
                sender_id = self._prolific_message_value(message, "sender_id")
                body = self._prolific_message_value(message, "body")
                sent_at = self._prolific_message_value(message, "sent_at")
                msg = exp.notifier.bold("Message from Prolific") + ":\n"
                msg += f"Sender: `{sender_id}` at {sent_at}\n"
                msg += f"> {body}"
                messages.append(msg)
            exp.notifier.notify(exp.notifier.combine(*messages))

    @staticmethod
    def _prolific_message_value(message, key):
        candidates = PROLIFIC_MESSAGE_FIELD_ALIASES.get(key, (key,))
        for candidate in candidates:
            if candidate in message:
                return message[candidate]
        return None

    @classmethod
    def _prolific_message_hash(cls, message):
        fields = {
            key: cls._prolific_message_value(message, key)
            for key in ["id", "sender_id", "body", "sent_at"]
        }
        if not any(fields.values()):
            fields = message

        serialized = json.dumps(fields, sort_keys=True, default=str)
        return hashlib.md5(serialized.encode()).hexdigest()


class DevProlificRecruiter(
    PsyNetProlificRecruiterMixin, dallinger.recruiters.DevProlificRecruiter
):
    def open_recruitment(self, n: int = 1) -> dict:
        """Open a simulated Prolific study, saying that nothing was created."""
        response = super().open_recruitment(n=n)
        if n <= 0:
            return response
        response["message"] = (
            "Prolific study simulated in debug mode; nothing was created on Prolific"
        )
        return response

    def _live_submission_status(self, assignment_id: str) -> str:
        """Dev mode has no live row; report ACTIVE so local submit exercises COMPLETE."""
        return "ACTIVE"


class MockProlificRecruiter(
    PsyNetRecruiterMixin, dallinger.recruiters.MockProlificRecruiter
):
    pass


# Lab Recruiter
@dataclass
class LabRecruitmentStatus(RecruitmentStatus):
    pass


class BaseLabRecruiter(
    PsyNetRecruiterMixin, PsyNetExitPageMixin, dallinger.recruiters.CLIRecruiter
):
    """
    The LabRecruiter base class.

    The external submission URL (where completion/failure outcomes are posted)
    can be overridden via the experiment config key ``lab_recruiter_external_submission_url``.
    Completion posts authenticate with ``lab_recruiter_auth_token``, normally
    set in ``~/.dallingerconfig``. Non-debug launches require it. Deployment
    copies the resolved config into the container environment, so the token
    reaches the deployed app under that same key.
    """

    post_timeout_seconds = 30
    reports_zero_outcomes = True

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.config = get_config()

        # Allow overriding external_submission_url via config
        url = self.config.get("lab_recruiter_external_submission_url", "")
        if url:
            self.external_submission_url = url

    def recruit(self, n=1):
        """Incremental recruitment isn't implemented for now, so we return an empty list."""
        return []

    def open_recruitment(self, n=1):
        """
        Return an empty list which otherwise would be a list of recruitment URLs.
        """
        return {"items": [], "message": ""}

    def close_recruitment(self):
        logger.info("No more participants required. Recruitment stopped.")

    def notify_duration_exceeded(self, participants, reference_time):
        """
        The participant has been working longer than the time defined in
        the "duration" config value.
        """
        _abandon_overdue_participants(participants)

    def _authorization_header(self):
        """Return a DRF Token header built from the configured auth token."""
        token = (self.config.get("lab_recruiter_auth_token", "") or "").strip()
        if not token:
            return None
        if token.lower() == "token":
            return None
        prefix, separator, value = token.partition(" ")
        if separator and prefix.lower() == "token":
            token = value.strip()
        return f"Token {token}"

    def validate_config(self, **kwargs):
        """Require a Lab Recruiter auth token for non-debug launches."""
        super().validate_config(**kwargs)
        if kwargs.get("mode") == "debug":
            return
        if not self._authorization_header():
            raise ValueError(
                "lab_recruiter_auth_token must be set in ~/.dallingerconfig "
                "before deploying with the lab recruiter. Store the raw key "
                "from drf_create_token (not the 'Token ' prefix)."
            )

    def reward_bonus(self, participant, amount, reason):
        """Lab Recruiter does not transfer bonuses through ``reward_bonus``."""
        raise RuntimeError(
            "Lab Recruiter reports terminal outcomes via "
            "report_submission_outcome, including a zero bonus. "
            "Do not call reward_bonus."
        )

    def report_submission_outcome(self, participant, amount, reason):
        """Report a terminal Lab Recruiter outcome, including a zero bonus."""
        _check_external_call_allowed()
        authorization = self._authorization_header()
        if not authorization:
            if (self.config.get("mode") or "") == "debug":
                logger.info(
                    "Skipping lab-recruiter completion POST in debug: "
                    "lab_recruiter_auth_token is not set."
                )
                return True
            logger.error(
                "Skipping lab-recruiter completion POST: "
                "lab_recruiter_auth_token is not set."
            )
            record_bonus_attempt_detail(
                participant, "lab_recruiter_auth_token is not set."
            )
            return False

        data = {
            "assignmentId": participant.assignment_id,
            "basePayment": self.config.get("base_payment"),
            "bonus": amount,
            "failed_reason": participant.failure_tags,
        }
        url = self.external_submission_url
        url += "/fail" if participant.failed else "/complete"

        try:
            response = requests.post(
                url,
                json=data,
                headers={"Authorization": authorization},
                timeout=self.post_timeout_seconds,
            )
            response.raise_for_status()
        except requests.RequestException as ex:
            logger.error(
                "Lab Recruiter completion POST to %s failed for assignment %s.",
                url,
                participant.assignment_id,
                exc_info=True,
            )
            record_bonus_attempt_detail(participant, str(ex))
            return False
        return True

    def after_rejected_consent(self, experiment, participant):
        """Post fail when the participant rejects consent and never reaches submission."""
        if bonus_is_settled(participant) or bonus_needs_review(participant):
            return
        participant.planned_bonus = 0.0
        participant.bonus_status = BONUS_STATUS_UNCONFIRMED
        record_bonus_attempt_detail(participant, NO_BONUS_ATTEMPT_RESULT)
        experiment.commit_payment_state()
        if not self.report_submission_outcome(
            participant, 0.0, experiment.bonus_reason()
        ):
            return
        experiment._record_payment_outcome_success(
            participant, 0.0, record_delivered=False
        )
        experiment.commit_payment_state()

    def get_status(self) -> LabRecruitmentStatus:
        """Return the status of the recruiter as a RecruitmentStatus."""
        from psynet.experiment import get_experiment

        all_participants = Participant.query.all()
        statuses = []
        for participant in all_participants:
            if participant.failed:
                statuses.append("FAILED")
            else:
                if participant.status == "working":
                    statuses.append("WORKING")
                else:
                    statuses.append("COMPLETED")
        status = super().get_status()
        status_counts = dict(Counter(statuses))
        exp = get_experiment()
        study_status = "Recruiting" if exp.need_more_participants else "Not recruiting"

        return LabRecruitmentStatus(
            recruiter_name=self.nickname,
            participant_status_counts=status_counts,
            study_id=status.study_id,
            study_status=study_status,
            study_cost=status.study_cost,
            currency="$",  # Default currency
        )


class LabRecruiter(BaseLabRecruiter):
    """
    The production lab-recruiter.

    """

    nickname = "lab-recruiter"
    external_submission_url = "https://recruiter.cococo-lab.cornell.edu/tasks"


class StagingLabRecruiter(BaseLabRecruiter):
    """
    The staging lab-recruiter.

    """

    nickname = "staging-lab-recruiter"
    external_submission_url = "https://recruiter-staging.cococo-lab.cornell.edu/tasks"


class DevLabRecruiter(DevRecruiter, BaseLabRecruiter):
    """
    The development lab-recruiter.

    Used by ``psynet debug local`` when ``debug_recruiter = dev-lab-recruiter``.
    Posts completion/failure to ``http://localhost:8000/tasks`` unless
    ``lab_recruiter_external_submission_url`` overrides it.
    """

    nickname = "dev-lab-recruiter"
    external_submission_url = "http://localhost:8000/tasks"


# Backward compatibility aliases
CapRecruitmentStatus = LabRecruitmentStatus
BaseCapRecruiter = BaseLabRecruiter
CapRecruiter = LabRecruiter
StagingCapRecruiter = StagingLabRecruiter
DevCapRecruiter = DevLabRecruiter


# Lucid Recruiter
@register_table
class LucidRID(SQLBase, SQLMixin):
    """Lucid survey entrant, keyed by Lucid's respondent ID (``rid``).

    Rows may exist before (or without) a PsyNet ``Participant``. When a
    participant is created with ``worker_id == rid``, ``participant_id`` is
    linked. Export separates identifying Lucid fields into
    ``lucid_entrant_identifiers.csv`` for ghost entrants.
    """

    __tablename__ = "lucid_rid"

    # These fields are removed from the database table as they are not needed.
    failed = None
    failed_reason = None
    time_of_death = None
    vars = None
    creation_time = None

    rid = Column(String, index=True, unique=True, nullable=False)
    participant_id = Column(Integer, ForeignKey("participant.id"), index=True)
    participant = relationship(
        "psynet.participant.Participant",
        foreign_keys=[participant_id],
    )
    registered_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, onupdate=func.now())

    completed_at = Column(DateTime)
    terminated_at = Column(DateTime)
    termination_reason = Column(String)
    termination_details = Column(String)

    # Lucid fields
    lucid_status = Column(String)
    lucid_status_code = Column(Integer)
    lucid_fulcrum_status = Column(Integer)
    lucid_market_place_code = Column(String)
    lucid_entry_date = Column(DateTime)
    lucid_last_date = Column(DateTime)
    lucid_panelist_id = Column(String)
    lucid_respondent_id = Column(String)
    lucid_supplier_id = Column(Integer)

    def link_participant(self, participant):
        """Associate this entrant with a Participant when one exists."""
        if participant is None:
            return
        if self.participant_id != participant.id:
            self.participant_id = participant.id

    def resolve_participant(self):
        """Return the linked participant, looking up by ``rid`` if needed.

        This method is read-only: it does not persist ``participant_id``.
        Durable linking happens at participant creation via
        :meth:`link_participant`.
        """
        if self.participant_id is not None:
            return self.participant
        return _latest_participant_for_worker_id(self.rid)

    def to_dict(self):
        return {
            "rid": self.rid,
            "participant_id": self.participant_id,
            "registered_at": self.registered_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
            "terminated_at": self.terminated_at,
            "termination_reason": self.termination_reason,
            "termination_details": self.termination_details,
            "lucid_status": self.lucid_status,
            "lucid_status_code": self.lucid_status_code,
            "lucid_fulcrum_status": self.lucid_fulcrum_status,
            "lucid_market_place_code": self.lucid_market_place_code,
            "lucid_entry_date": self.lucid_entry_date,
            "lucid_last_date": self.lucid_last_date,
            "lucid_panelist_id": self.lucid_panelist_id,
            "lucid_respondent_id": self.lucid_respondent_id,
            "lucid_supplier_id": self.lucid_supplier_id,
        }


@register_table
class LucidStatus(SQLBase, SQLMixin):
    __tablename__ = "lucid_status"

    # These fields are removed from the database table as they are not needed.
    failed = None
    failed_reason = None
    time_of_death = None
    vars = None

    status = Column(String)
    cost = Column(Float)
    currency = Column(String)
    exchange_rate = Column(Float)
    cost_per_survey = Column(Float)
    payment_per_hour = Column(Float)
    earnings_per_click = Column(Float)
    system_conversion = Column(Integer)
    completion_loi = Column(Integer)
    termination_loi = Column(Integer)
    last_complete_date = Column(DateTime)

    total_entrants = Column(Integer)
    total_completes = Column(Integer)
    total_screens = Column(Integer)
    drop_off_rate = Column(Float)
    conversion_rate = Column(Float)
    incidence_rate = Column(Float)

    def to_dict(self):
        return {
            "timestamp": self.creation_time,
            "status": self.status,
            "cost": self.cost,
            "currency": self.currency,
            "exchange_rate": self.exchange_rate,
            "cost_per_survey": self.cost_per_survey,
            "payment_per_hour": self.payment_per_hour,
            "earnings_per_click": self.earnings_per_click,
            "system_conversion": self.system_conversion,
            "completion_loi": self.completion_loi,
            "termination_loi": self.termination_loi,
            "last_complete_date": self.last_complete_date,
            "total_entrants": self.total_entrants,
            "total_screens": self.total_screens,
            "total_completes": self.total_completes,
            "drop_off_rate": self.drop_off_rate,
            "conversion_rate": self.conversion_rate,
            "incidence_rate": self.incidence_rate,
        }


class LucidRecruiterException(Exception):
    """Custom exception for LucidRecruiter"""


class LucidIdentifierMismatch(Exception):
    """A request's Lucid identifiers name different respondents."""


@dataclass
class LucidRecruitmentStatus(RecruitmentStatus):
    survey_sid: str
    survey_number: int | None
    total_completes: int
    total_entrants: int
    total_screens: int
    completion_loi: int
    drop_off_rate: float
    conversion_rate: float
    incidence_rate: float
    payment_per_hour: float
    exchange_rate: float
    cost_per_survey: float
    earnings_per_click: float
    system_conversion: int
    termination_loi: int
    last_complete_date: str | None
    config: dict


class BaseLucidRecruiter(PsyNetRecruiterMixin, dallinger.recruiters.CLIRecruiter):
    supported_early_exit_paths = frozenset(
        {exit_domain.ExitPath.TERMINATE_PANEL_SESSION}
    )
    supports_delayed_publishing = True
    # Lucid forbids showing rewards inside the survey.
    shows_reward_by_default = False
    reports_zero_outcomes = True
    MARKETPLACE_CODE = "Marketplace codes"
    CLOCK_TIMEOUT_GRACE_S = 60
    IN_SURVEY = "Currently in Client Survey or Drop"
    COMPLETED = "Returned as Complete"
    TERMINATED = "Returned as Terminate"
    SURVEY_CLOSED = "Survey Closed"
    survey_codes = ["awarded", "pending", "paused", "live", "complete", "archived"]
    client_codes = {
        # See https://support.lucidhq.com/s/article/Client-Response-Codes
        -1: MARKETPLACE_CODE,
        1: IN_SURVEY,
        10: COMPLETED,  # Returned as Complete from PsyNet
        11: COMPLETED,  # Adjusted Complete
        20: TERMINATED,  # Terminated from PsyNet
        26: TERMINATED,  # Adjusted Terminate
        28: TERMINATED,  # Adjusted Terminate
        30: TERMINATED,  # Quality termination
        33: TERMINATED,  # Speeder
        34: TERMINATED,  # Open End Terminate
        35: TERMINATED,  # Encryption Failure
        38: TERMINATED,  # Adjusted to Terminate
        134: TERMINATED,  # Encryption Failure at Client Survey
        135: TERMINATED,  # Encryption Failure at Marketplace Return
        136: TERMINATED,  # Survey Closed
        137: TERMINATED,  # Verify Callback Failure
        233: TERMINATED,  # Invalid Client Response Status
        235: TERMINATED,  # Secure Client Callback Failure
        40: TERMINATED,  # Client Survey Quota Full
        60: TERMINATED,  # Quality Terminate on Pre-Client Intermediary Page
        62: TERMINATED,  # Declined Routing on Pre-Client Intermediary Page
        66: TERMINATED,  # Declined Routing on Pre-Client Intermediary Page
        91: TERMINATED,  # Incorrectly Formatted Redirect
        110: TERMINATED,  # Used for specific opt-in studies
        70: COMPLETED,  # Audience: Returned as Complete
        80: TERMINATED,  # Audience: Returned as Terminate
    }

    market_place_codes = {
        -6: "Sent to Marketplace Intermediate",
        -5: "Sent to External Intermediate",
        -1: "Error",
        1: "In Screener",
        3: "In Client Survey",
        21: "Industry Lockout",
        23: "Standard Qualification",
        24: "Custom Qualification",
        120: "Pre-Client Survey Opt Out",
        122: "Return to Marketplace Opt Out",
        123: "Max Client Survey Entries",
        124: "Max Time in Router",
        125: "Max Time in Router Warning Opt Out",
        126: "Max Answer Limit",
        30: "Quality Term: Unique IP",
        31: "Quality Term: RelevantID Duplicate",
        32: "Quality Term: Invalid Traffic",
        35: "Quality Term: Supplier PID Duplicate",
        36: "Quality Term: Cookie Duplicate",
        37: "Quality Term: GEO IP Mismatch",
        38: "Quality Term: RelevantID** Fraud Profile",
        131: "Quality Term: Supplier Encryption Failure",
        132: "Quality Term: Blocked PID",
        133: "Quality Term: Blocked IP",
        134: "Quality Term: Max Completes per Day Terminate",
        138: "Quality Term: Survey Group Cookie Duplicate",
        139: "Quality Term: Survey Group Supplier PID Duplicate",
        230: "Quality Term: Survey Group Unique IP",
        234: "OFAC Term: Blocked Country IP",
        236: "Privacy Term: No Privacy Consent",
        237: "Privacy Term: Minimum Age",
        238: "Quality Term: Found on Deny List",
        240: "Quality Term: Invalid Browser",
        241: "Quality Term: Respondent Threshold Limit",
        242: "Quality Term: Respondent Quality Score",
        243: "Quality Term: Marketplace Signature Check",
        40: "Overquota: Quota Full",
        41: "Overquota: Supplier Allocation",
        42: "Overquota: Survey Closed for Entry",
        50: "Financial Term: CPI Below Supplier's Rate Card",
        98: "Exit: End of Router",
    }

    """
    The LucidRecruiter base class
    """

    show_early_exit_button = True
    show_abort_button = True
    show_termination_button = True

    required_consent_page = LucidConsent.LucidConsentPage
    optional_consent_pages = (
        AudiovisualConsent.AudiovisualConsentPage,
        OpenScienceConsent.OpenScienceConsentPage,
    )

    def plan_exit(
        self,
        experiment,
        participant,
        context: exit_domain.ExitContext,
    ) -> exit_domain.ExitPlan:
        """Plan completion or termination of a Lucid panel session."""
        if context in {
            exit_domain.ExitContext.UNSUCCESSFUL,
            exit_domain.ExitContext.REJECTED_CONSENT,
        }:
            return exit_domain.ExitPlan.create(
                context=context,
                path=exit_domain.ExitPath.TERMINATE_PANEL_SESSION,
                payment=None,
                payment_state=exit_domain.PaymentState.NOT_APPLICABLE,
                currency=get_config().get("currency", "$"),
            ).mark_committed()
        return super().plan_exit(experiment, participant, context)

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.config = get_config()
        # Lucid recruitment already defaults to hiding rewards; only an
        # explicit opt-in has to be refused.
        if self.config.get("show_reward", None) is True:
            raise RuntimeError(
                "Lucid recruitment requires `show_reward` to be set to `False`."
            )
        self.mailer = get_mailer(self.config)
        self.notifies_admin = admin_notifier(self.config)
        recruitment_config = json.loads(self.config.get("lucid_recruitment_config"))

        self.lucidservice = self._create_lucid_service(recruitment_config)
        self.store = kwargs.get("store", RedisStore())

    def _create_lucid_service(self, recruitment_config):
        """Return the Lucid API client that this recruiter uses."""
        return get_lucid_service(self.config, recruitment_config)

    def recruit(self, n=1):
        """Reopen entry if ``close_recruitment`` paused it; Lucid sends the entrants."""
        if n <= 0:
            return []
        if not self.in_progress:
            if not self.config.get("auto_recruit"):
                logger.debug("auto_recruit is False: recruitment suppressed")
                return []
            if not self._is_recruitment_deferred():
                logger.warning(
                    "Skipping Lucid recruitment: no survey is in progress and "
                    "recruitment was not deferred."
                )
                return []
            return self._open_deferred_recruitment(n=n)
        self._resume_entry()
        return []

    def get_status(self, submissions=None) -> LucidRecruitmentStatus:
        raw_config = self.config.get("lucid_recruitment_config")
        recruitment_config = json.loads(raw_config) if raw_config else {}
        survey_number = self.current_survey_number()
        if survey_number is None:
            logger.info(
                "Skipping Lucid status check because no current survey number is recorded."
            )
            return LucidRecruitmentStatus(
                recruiter_name=self.nickname,
                participant_status_counts={},
                study_id="",
                study_status="",
                study_cost=0,
                currency="",
                survey_sid="",
                survey_number=None,
                total_completes=0,
                total_entrants=0,
                total_screens=0,
                completion_loi=0,
                drop_off_rate=0,
                conversion_rate=0,
                incidence_rate=0,
                cost_per_survey=0,
                payment_per_hour=0,
                earnings_per_click=0,
                system_conversion=0,
                termination_loi=0,
                last_complete_date=None,
                exchange_rate=0,
                config=recruitment_config,
            )
        summary = self.lucidservice.get_summary(survey_number)
        cost = summary["cost"]
        total_completes = summary["total_completes"]
        completion_loi = summary["completion_loi"]

        drop_off_rate = 0
        conversion_rate = 0
        incidence_rate = 0
        submission_status_counts = {}

        if submissions is None:
            submissions = self.lucidservice.get_submissions(survey_number)
        if submissions is not None:
            respondents = pd.DataFrame(submissions)
            if len(respondents) > 0 and "client_status" in respondents.columns:
                respondents["status"] = respondents.client_status.apply(
                    lambda x: self.client_codes.get(x, "Unknown")
                )
                submission_status_counts = (
                    respondents["status"].value_counts().to_dict()
                )
                respondents["market_place_code"] = respondents.fulcrum_status.apply(
                    lambda x: self.market_place_codes.get(x, "Unknown")
                )

                MARKETPLACE_CODE = self.MARKETPLACE_CODE  # noqa: F841
                COMPLETED_CODE = self.COMPLETED  # noqa: F841
                IN_SURVEY_CODE = self.IN_SURVEY  # noqa: F841
                after_screener = respondents.query("status != @MARKETPLACE_CODE")
                completes = respondents.query("status == @COMPLETED_CODE")
                in_survey = respondents.query("status == @IN_SURVEY_CODE")
                drop_off_rate = (
                    len(in_survey) / len(after_screener)
                    if len(after_screener) > 0
                    else 0
                )
                conversion_rate = (
                    len(completes) / len(after_screener)
                    if len(after_screener) > 0
                    else 0
                )

                pattern = "Privacy Term|Quality Term|Financial Term|OFAC Term|Custom Qualification|Standard Qualification"
                n_returned_because_of_qualifications = (
                    respondents.market_place_code.str.contains(
                        pattern, regex=True
                    ).sum()
                )

                n_potential_completes = (
                    len(completes) + n_returned_because_of_qualifications
                )
                incidence_rate = float(
                    len(completes) / n_potential_completes
                    if n_potential_completes > 0
                    else 0.0
                )

        cost_per_survey = (cost / total_completes) if total_completes > 0 else 0
        payment_per_hour = completion_loi / 60 * cost_per_survey

        return LucidRecruitmentStatus(
            recruiter_name=self.nickname,
            participant_status_counts=submission_status_counts,
            study_id=self.current_survey_number(),
            study_status=summary["status"],
            study_cost=summary["cost"],
            survey_sid=self.current_survey_sid(),
            survey_number=self.current_survey_number(),
            total_completes=summary["total_completes"],
            total_entrants=summary["total_entrants"],
            total_screens=summary["total_screens"],
            currency=summary["currency"],
            completion_loi=summary["completion_loi"],
            drop_off_rate=drop_off_rate,
            conversion_rate=conversion_rate,
            incidence_rate=incidence_rate,
            cost_per_survey=cost_per_survey,
            payment_per_hour=payment_per_hour,
            earnings_per_click=summary["epc"],
            system_conversion=summary["system_conversion"],
            termination_loi=summary["termination_loi"],
            last_complete_date=summary["last_complete_date"],
            exchange_rate=summary["exchange_rate"],
            config=recruitment_config,
        )

    def notify_duration_exceeded(self, participants, reference_time):
        """
        The participant has been working longer than the time defined in
        the "duration" config value.
        """
        _abandon_overdue_participants(participants)

    def run_checks(self):
        self._recheck_paused_entry()
        survey_number = self.current_survey_number()
        if survey_number is None:
            self._recheck_deferred_recruitment()
            return
        logger.info("Polling Lucid API to count entry_df")

        submissions = self.lucidservice.get_submissions(survey_number)
        if submissions is None or len(submissions) == 0:
            return
        respondents = pd.DataFrame(submissions)
        status = self.get_status(submissions)

        if len(respondents) > 0:
            respondents["status"] = respondents.client_status.apply(
                lambda x: self.client_codes.get(x, "Unknown")
            )
            respondents["market_place_code"] = respondents.fulcrum_status.apply(
                lambda x: self.market_place_codes.get(x, "Unknown")
            )

            all_entrants = LucidRID.query.all()
            entrants_dict = {entrant.rid: entrant for entrant in all_entrants}

            lucid_entrants = []

            for _, row in respondents.iterrows():
                if row.respondent_id in entrants_dict:
                    entrant = entrants_dict[row.respondent_id]
                    changed = False
                    fields_to_update = {
                        "lucid_status": "status",
                        "lucid_status_code": "client_status",
                        "lucid_fulcrum_status": "fulcrum_status",
                        "lucid_market_place_code": "market_place_code",
                        "lucid_last_date": "last_date",
                    }
                    for field, api_field in fields_to_update.items():
                        if getattr(entrant, field) != row[api_field]:
                            setattr(entrant, field, row[api_field])
                            changed = True
                    if (
                        row.client_status == LucidService.COMPLETE_CLIENT_STATUS
                        and entrant.completed_at is None
                        and entrant.terminated_at is None
                    ):
                        entrant.completed_at = datetime.now()
                        changed = True
                    if changed:
                        db.session.add(entrant)
                else:
                    entrant = LucidRID(
                        rid=row.respondent_id,
                        lucid_status=row.status,
                        lucid_status_code=row.client_status,
                        lucid_fulcrum_status=row.fulcrum_status,
                        lucid_market_place_code=row.market_place_code,
                        lucid_entry_date=row.entry_date,
                        lucid_last_date=row.last_date,
                        lucid_panelist_id=row.panelist_id,
                        lucid_respondent_id=row.respondent_id,
                        lucid_supplier_id=row.supplier_id,
                        completed_at=(
                            datetime.now()
                            if row.client_status == LucidService.COMPLETE_CLIENT_STATUS
                            else None
                        ),
                    )
                    db.session.add(entrant)
                lucid_entrants.append(entrant)

        logger.info(
            f"Payment per hour: {status.payment_per_hour:.2f} {status.currency}"
        )
        logger.info(f"Drop off rate: {status.drop_off_rate:.2%}")
        logger.info(f"Conversion rate: {status.conversion_rate:.2%}")
        logger.info(f"Incidence rate: {status.incidence_rate:.2%}")
        blocked_fields = [
            "recruiter_name",
            "participant_status_counts",
            "study_id",
            "study_status",
            "study_cost",
            "survey_sid",
            "survey_number",
            "config",
        ]
        status_entry = LucidStatus(
            # From the summary
            status=status.study_status,
            cost=status.study_cost,
            **{
                k: v
                for k, v in status.__dict__.items()
                if not k in blocked_fields  # noqa: E713
            },
        )
        db.session.add(status_entry)

        unfailed_entrants = LucidRID.query.filter_by(
            terminated_at=None, completed_at=None
        ).all()
        logger.info(f"Found {len(unfailed_entrants)} of which are not failed")
        now = datetime.now()

        for entrant in unfailed_entrants:
            if (
                entrant.registered_at
                + timedelta(seconds=self.initial_response_within_s)
                > now
            ):
                # skip entrants that have not been registered long enough
                continue
            if entrant.completed_at is not None:
                # skip completed entrants
                continue
            if entrant.terminated_at is not None:
                # skip terminated entrants
                continue

            participant = entrant.resolve_participant()
            reason = self._clock_termination_reason(entrant, participant, now)
            if reason:
                try:
                    participant_info = (
                        {"participant": participant}
                        if participant
                        else {"assignment_id": entrant.rid}
                    )
                    self.terminate_participant(reason=reason, **participant_info)

                    logger.info(
                        f"Successfully terminated participant with RID '{entrant.rid}'."
                    )
                except Exception as e:
                    logger.error(
                        f"Error terminating participant with RID '{entrant.rid}': {e}"
                    )

    def _clock_termination_reason(self, entrant, participant, now):
        """Return why the clock should terminate this entrant, or ``None``.

        The browser enforces the overall time limit, but a participant who
        closes the tab stays ``working`` forever and keeps a paused survey
        from completing. The grace period lets the browser terminate first.
        """
        if participant is None:
            # Do not terminate participants who did not pass the qualifications
            if entrant.lucid_status != self.MARKETPLACE_CODE:
                return "never-entered-experiment"
            return None

        if Response.query.filter_by(participant_id=participant.id).first() is None:
            return "first-response-timeout"

        limit_s = self.termination_time_in_s
        if (
            limit_s is not None
            and participant.status == "working"
            and now
            > entrant.registered_at
            + timedelta(seconds=limit_s + self.CLOCK_TIMEOUT_GRACE_S)
        ):
            return f"overall-timeout-{limit_s}s"
        return None

    def get_survey_storage_key(self, name):
        experiment_id = self.config.get("id")
        return f"{self.__class__.__name__}:{experiment_id}:{name}"

    @property
    def in_progress(self):
        """Does a Lucid survey for the current experiment ID already exist?"""
        return self.current_survey_number() is not None

    def check_consents(self, consents):
        super().check_consents(consents)
        error_msg = "Lucid recruitment requires consent 'LucidConsent' and optionally one of `AudiovisualConsent` or `OpenScienceConsent` (in this order)."
        if isinstance(consents[0], self.required_consent_page):
            if len(consents) == 1:
                pass
            elif len(consents) == 2 and isinstance(
                consents[1], self.optional_consent_pages
            ):
                pass
            else:
                raise RuntimeError(error_msg)
        else:
            raise RuntimeError(error_msg)

    def current_survey_number(self):
        """
        Return the survey number associated with the active experiment ID
        if any such survey exists.
        """
        return self.store.get(self.get_survey_storage_key("survey_number"))

    def current_survey_sid(self):
        """
        Return the survey SID associated with the active experiment ID
        if any such survey exists.
        """
        return self.store.get(self.get_survey_storage_key("survey_sid"))

    @contextmanager
    def _cap_lucid_recruitment_config_for_archive(self, experiment=None):
        """Cap explicit ``survey['Quota']`` to remaining need on archive redeploys."""
        service = getattr(self, "lucidservice", None)
        recruitment_config = getattr(service, "recruitment_config", None)
        if not isinstance(recruitment_config, dict):
            yield
            return

        survey_config = recruitment_config.get("survey")
        if not isinstance(survey_config, dict):
            yield
            return

        explicit_quota = survey_config.get("Quota")
        if (
            not isinstance(explicit_quota, (int, float))
            or isinstance(explicit_quota, bool)
            or not isfinite(explicit_quota)
        ):
            yield
            return

        cap = self._archive_explicit_quota_cap(experiment=experiment)
        if cap is None or explicit_quota <= cap:
            yield
            return

        logger.warning(
            "Redeploying from archive: capping explicit "
            "lucid_recruitment_config['survey']['Quota'] from %s to %i.",
            explicit_quota,
            cap,
        )
        capped_survey = {**survey_config, "Quota": cap}
        service.recruitment_config = {**recruitment_config, "survey": capped_survey}
        try:
            yield
        finally:
            service.recruitment_config = recruitment_config

    def open_recruitment(self, n=1):
        """Open a connection to Lucid and create a survey."""
        from .experiment import get_experiment
        from .utils import get_config

        if n <= 0:
            self.lucidservice.log(
                f"Skipping Lucid recruitment: no new participants required (n={n})."
            )
            self._set_recruitment_deferred(True)
            return _zero_recruitment_response()

        self.lucidservice.log(f"Opening initial recruitment for {n} participants.")
        if self.in_progress:
            raise LucidRecruiterException(
                "Tried to open recruitment on already open recruiter."
            )

        experiment = get_experiment()
        wage_per_hour = get_config().get("wage_per_hour")
        estimated_duration = experiment.estimated_completion_time(wage_per_hour)
        create_survey_request_params = {
            "bid_length_of_interview": ceil(estimated_duration / 60),
            "live_url": self.ad_url.replace("http://", "https://"),
            "name": self.config.get("title"),
            "quota": n,
            "quota_cpi": round(
                experiment.estimated_max_reward(wage_per_hour),
                2,
            ),
        }

        with self._cap_lucid_recruitment_config_for_archive(experiment):
            survey_info = self.lucidservice.create_survey(
                self.config.get("publish_experiment"), **create_survey_request_params
            )
        self._record_current_survey_number(survey_info["SurveyNumber"])
        self._record_survey_sid(survey_info["SurveySID"])

        # Lucid Marketplace automatically adds 6 qualifications to US studies
        # when a survey is created (Age, Gender, Zip, Ethnicity, Hispanic, Standard HHI US).
        # We update the qualifications in this case to remove these constraints on the participants.
        # See https://developer.lucidhq.com/#post-create-a-survey
        survey_number = self.current_survey_number()
        if self.lucidservice.recruitment_config["survey"]["CountryLanguageID"] == 9:
            self.lucidservice.remove_default_qualifications_from_survey(survey_number)

        self.lucidservice.add_qualifications_to_survey(survey_number)

        url = survey_info["ClientSurveyLiveURL"]
        self.lucidservice.log(
            f"Done creating Lucid project and survey: {survey_number}."
        )
        self.lucidservice.log(
            f"Lucid reports: https://marketplace.samplicio.us/fulcrum/next/surveys/{survey_number}/reports"
        )
        self.lucidservice.log("---------> " + url)
        self.lucidservice.log("----------")

        survey_id = self.current_survey_number()
        if survey_id is None:
            self.lucidservice.log("No survey in progress: Recruitment aborted.")
            return

        lucid_url = (
            f"https://marketplace.samplicio.us/fulcrum/next/surveys/{survey_id}/quotas"
        )
        message = f"Lucid survey {survey_id} created successfully. URL: {lucid_url}"
        self._set_recruitment_deferred(False)

        return {
            "items": [url],
            "message": message,
        }

    def close_recruitment(self):
        """Stop new entrants, and complete the survey once nobody is still working.

        PsyNet calls this as soon as finished plus working participants cover
        the target. Lucid records anyone who returns after the survey leaves
        ``live`` as Survey Closed (code 136) rather than as a complete, so while
        participants are still working the survey stays ``live`` and entry is
        paused by lowering its total quota to the completes Lucid already has.
        ``run_checks`` re-evaluates recruitment every minute while entry is
        paused, which completes the survey once the last working participant
        has finished or timed out, or reopens entry if more are needed.
        """
        survey_number = self.current_survey_number()
        if survey_number is None:
            return
        try:
            if self.lucidservice.get_survey_status(survey_number) != "live":
                return
            if self._n_working_participants() == 0:
                self.lucidservice.change_status(survey_number, "complete")
                self.store.set(self._paused_quantity_key, "")
            elif not self._paused_quantity():
                quantity, completes = (
                    self.lucidservice.get_survey_quantity_and_completes(survey_number)
                )
                self.lucidservice.set_survey_quantity(survey_number, completes)
                self.store.set(self._paused_quantity_key, quantity)
                self.lucidservice.log(
                    f"Paused entry to survey {survey_number} while participants finish."
                )
        except Exception:
            logger.warning(
                "Failed to close Lucid survey %s; it may keep fielding.",
                survey_number,
                exc_info=True,
            )

    def _resume_entry(self):
        """Restore the total quota that ``close_recruitment`` lowered, if any."""
        quantity = self._paused_quantity()
        if not quantity:
            return
        survey_number = self.current_survey_number()
        try:
            self.lucidservice.set_survey_quantity(survey_number, quantity)
            self.store.set(self._paused_quantity_key, "")
            self.lucidservice.log(f"Reopened entry to survey {survey_number}.")
        except Exception:
            logger.warning(
                "Failed to reopen entry to Lucid survey %s.",
                survey_number,
                exc_info=True,
            )

    def _recheck_paused_entry(self):
        """Let the experiment complete or reopen a survey whose entry is paused."""
        if not self._paused_quantity():
            return
        from .experiment import get_experiment

        get_experiment().recruit()

    @property
    def _paused_quantity_key(self):
        return self.get_survey_storage_key("paused_quantity")

    def _paused_quantity(self):
        """Return the total quota to restore when entry is paused, else ``None``."""
        value = self.store.get(self._paused_quantity_key)
        return int(value) if value else None

    @staticmethod
    def _n_working_participants():
        return Participant.query.filter_by(status="working", failed=False).count()

    def normalize_entry_information(self, entry_information):
        """Accepts data from the recruited user and returns data needed to validate,
        create or load a Dallinger Participant.

        See :func:`~dallinger.experiment.Experiment.create_participant` for
        details.

        The default implementation extracts ``hit_id``, ``assignment_id``, and
        ``worker_id`` values directly from ``entry_information``.

        This implementation extracts the ``RID`` from ``entry_information``
        and assigns the value to ``hit_id``, ``assignment_id``, and ``worker_id``.
        """

        rid = entry_information.get("RID")
        hit_id = entry_information.get("hit_id")
        if hit_id is None:
            hit_id = entry_information.get("hitId")

        if rid is None and hit_id is None:
            raise LucidRecruiterException(
                "Either `RID` or `hit_id` has to be present in `entry_information`."
            )

        if rid is None:
            rid = hit_id

        # Dallinger's /participant and /load-participant routes call this
        # without committing, so the new RID must be committed here.
        try:
            lucid_rid = LucidRID.query.filter_by(rid=rid).one()
        except NoResultFound:
            self.lucidservice.log(f"Saving RID '{rid}' into the database.")
            lucid_rid = LucidRID(rid=rid)
            db.session.add(lucid_rid)
            db.session.commit()
        except MultipleResultsFound:
            raise MultipleResultsFound(
                f"Multiple rows for Lucid RID '{rid}' found. This should never happen."
            )

        participant_data = {
            "hit_id": rid,
            "assignment_id": rid,
            "worker_id": rid,
        }

        if entry_information:
            participant_data["entry_information"] = entry_information

        return participant_data

    def link_lucid_rid_to_participant(self, participant):
        """Link the LucidRID row for this participant's RID when present."""
        if participant is None or participant.worker_id is None:
            return
        try:
            lucid_rid = LucidRID.query.filter_by(rid=participant.worker_id).one()
        except NoResultFound:
            return
        except MultipleResultsFound:
            raise MultipleResultsFound(
                f"Multiple rows for Lucid RID '{participant.worker_id}' found. "
                "This should never happen."
            )
        lucid_rid.link_participant(participant)

    def exit_response(self, experiment, participant):
        """
        Delegate to the experiment for possible values to show to the
        participant and complete the survey.
        """
        external_submit_url = self.external_submit_url(participant=participant)
        self.lucidservice.log(f"Exit redirect: {external_submit_url}")

        return render_template_with_translations(
            "exit_recruiter_lucid.html",
            external_submit_url=external_submit_url,
        )

    def decide_payment(self, participant, *, experiment) -> exit_domain.PaymentDecision:
        """Keep terminated Lucid sessions at returned with no PsyNet payment."""
        del experiment
        if self._committed_panel_termination(participant) is not None:
            return exit_domain.PaymentDecision(
                status="returned",
                platform_base=0.0,
                bonus=0.0,
            )
        return exit_domain.PaymentDecision(
            status=self.completion_status(participant),
            platform_base=0.0,
            bonus=0.0,
        )

    def reward_bonus(self, participant, amount, reason):
        """Lucid does not transfer bonuses through ``reward_bonus``."""
        raise RuntimeError(
            "Lucid reports terminal outcomes via "
            "report_submission_outcome, including a zero bonus. "
            "Do not call reward_bonus."
        )

    def report_submission_outcome(self, participant, amount, reason):
        """Complete or terminate the respondent on Lucid, even with a zero bonus.

        Returns False if the Lucid complete or terminate call raises.
        """
        _check_external_call_allowed()
        try:
            if self._committed_panel_termination(participant) is not None:
                # The exit flow already terminated the panel session; a second
                # call would report a different disposition for the same RID.
                return True
            if participant is not None and participant.progress == 1:
                self.complete_participant(participant.assignment_id)
            else:
                responses = (
                    Response.query.filter_by(participant_id=participant.id)
                    .order_by(Response.creation_time)
                    .all()
                )
                if responses and responses[-1].answer == {"lucid_consent": False}:
                    reason = "consent-rejected"
                else:
                    reason = "participant-did-not-complete"
                self.terminate_participant(
                    participant=participant, reason=reason, raise_on_error=True
                )
        except Exception as ex:
            logger.exception(
                "Lucid outcome report failed for participant %s.",
                getattr(participant, "id", None),
            )
            record_bonus_attempt_detail(participant, str(ex))
            return False
        return True

    def _record_current_survey_number(self, survey_number):
        self.store.set(self.get_survey_storage_key("survey_number"), survey_number)

    def _record_survey_sid(self, survey_sid):
        self.store.set(self.get_survey_storage_key("survey_sid"), survey_sid)

    def _committed_panel_termination(self, participant):
        """Return a committed Lucid terminate plan, if the session has one."""
        plan = exit_domain._committed_exit_plan(participant)
        if (
            plan is not None
            and plan.path is exit_domain.ExitPath.TERMINATE_PANEL_SESSION
        ):
            return plan
        return None

    def _panel_termination_url(self, participant, assignment_id=None):
        """Build a Lucid terminate callback, never a Complete (RIS 10) URL."""
        return self.external_submit_url(
            participant=participant,
            assignment_id=assignment_id,
            allow_complete=False,
        )

    def external_submit_url(
        self, participant=None, assignment_id=None, *, allow_complete=True
    ):
        if participant is None and assignment_id is None:
            raise RuntimeError(
                "Error generating 'external_submit_url': One of 'participant' or 'assignment_id' needs to be provided."
            )
        data = self._submit_url_data(
            participant, assignment_id, allow_complete=allow_complete
        )
        return self.lucidservice.generate_submit_url(ris=data["ris"], rid=data["rid"])

    def data_for_submit_url(self, participant, assignment_id):
        return self._submit_url_data(participant, assignment_id, allow_complete=True)

    def _submit_url_data(self, participant, assignment_id, *, allow_complete):
        """Choose Lucid's RIS code for a callback URL."""
        ris = 20
        if participant is not None:
            assignment_id = participant.assignment_id
            failure_tags = getattr(participant, "failure_tags", None) or []
            if "performance_check" in failure_tags:
                ris = 30
            elif allow_complete and participant.progress == 1:
                ris = 10
        return {"rid": assignment_id, "ris": ris}

    def time_until_termination_in_s(self, rid):
        return self.lucidservice.time_until_termination_in_s(rid)

    def complete_participant(self, rid):
        return self.lucidservice.complete_respondent(rid)

    def terminate_participant(
        self,
        participant=None,
        assignment_id=None,
        reason=None,
        details=None,
        *,
        raise_on_error=False,
    ):
        """Terminate a Lucid participant and return their terminate URL.

        :meth:`LucidService.terminate_respondent` commits as soon as Lucid
        confirms, so this always raises inside timeline steps; call it from
        an ``AsyncCodeBlock`` there. Lucid API failures are logged rather
        than raised unless ``raise_on_error`` is set, because most callers
        are timeout handlers that must still send the participant back to
        the panel.
        """
        assert participant or assignment_id
        assert not (participant and assignment_id)
        _check_external_call_allowed()

        if participant:
            assignment_id = participant.assignment_id
            if reason in {"early_exit", "early-exit-button", "terminate-button"}:
                participant.early_exited = True
                if participant.module_state:
                    participant.module_state.mark_early_exited()

            participant.failed = True
            participant.failed_reason = reason
            participant.status = "returned"
        try:
            logger.info(
                f"Terminating respondent with RID '{assignment_id}'. Reason: '{reason}'"
            )
            self.lucidservice.terminate_respondent(assignment_id, reason, details)
        except Exception as e:
            logger.error(
                f"Error terminating respondent with RID '{assignment_id}': {e}"
            )
            if raise_on_error:
                raise

        return self.external_submit_url(assignment_id=assignment_id)

    def execute_early_exit_plan(
        self, experiment, participant, plan: exit_domain.ExitPlan
    ) -> None:
        """Terminate the panel session described by a Lucid exit plan.

        Voluntary Leave terminates via the Lucid API within the route's
        transaction. Error recovery preserves Lucid's established behavior:
        the error route records termination details and the browser follows
        the generated terminate URL, without a second API termination.
        """
        super().execute_early_exit_plan(experiment, participant, plan)
        if plan.context is exit_domain.ExitContext.ERROR_RECOVERY:
            # The error route has already recorded termination details. The
            # browser's terminate URL remains the sole external handoff.
            return
        self.terminate_participant(
            participant=participant,
            reason="early_exit",
            raise_on_error=True,
        )

    def release_participant(self, experiment, participant) -> TimelineLogic:
        """Return terminated sessions directly to Lucid without submission."""
        if self._committed_panel_termination(participant) is not None:
            from .page import ExecuteFrontEndJS

            url = self._panel_termination_url(participant)
            return ExecuteFrontEndJS(f"window.location.replace({json.dumps(url)})")
        return super().release_participant(experiment, participant)

    def _standard_voluntary_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan voluntary return of the participant to Lucid.

        Lucid never pays through PsyNet, and termination is always available,
        so the below-threshold return-without-payment path is not used.
        """
        del experiment, participant
        _p = get_translator(context=True)
        path = exit_domain.ExitPath.TERMINATE_PANEL_SESSION
        confirmation = self._early_exit_confirmation(
            _p(
                "early_exit_lucid",
                "If you leave now, you will not be able to continue later, and "
                "you will return to your panel provider. This session will "
                "not issue a payment; any payment depends on your panel "
                "provider's rules. Your responses so far will still be saved.",
            ),
            path=path,
        )
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.VOLUNTARY,
            path=path,
            payment=None,
            payment_state=exit_domain.PaymentState.NOT_APPLICABLE,
            currency=get_config().get("currency", "$"),
            confirmation=confirmation,
        )

    def _standard_error_recovery_exit_plan(
        self, experiment, participant
    ) -> exit_domain.ExitPlan:
        """Plan error recovery through Lucid's panel handoff."""
        del experiment, participant
        return exit_domain.ExitPlan.create(
            context=exit_domain.ExitContext.ERROR_RECOVERY,
            path=exit_domain.ExitPath.TERMINATE_PANEL_SESSION,
            payment=None,
            payment_state=exit_domain.PaymentState.NOT_APPLICABLE,
            currency=get_config().get("currency", "$"),
        )

    def shows_error_recovery_page(self, plan: exit_domain.ExitPlan) -> bool:
        """Lucid recovery explains the panel return before redirecting."""
        return plan.context is exit_domain.ExitContext.ERROR_RECOVERY

    def error_page_presentation(
        self,
        *,
        participant=None,
        plan: exit_domain.ExitPlan | None = None,
        assignment_id: str | None = None,
        external_submit_url: str | None = None,
        contact_address: str | None = None,
    ) -> exit_domain.ErrorRecoveryPresentation:
        """Explain Lucid's return to the participant's panel provider."""
        self._check_stale_error_page_override()
        del contact_address
        _p = get_translator(context=True)
        if external_submit_url is None:
            if participant is None:
                external_submit_url = self._panel_termination_url(
                    None, assignment_id=assignment_id
                )
            else:
                external_submit_url = self._panel_termination_url(participant)
        if participant is None or plan is None:
            message = self._error_recovery_body(
                _p(
                    "lucid_error",
                    "We will return you to your panel in a few seconds.",
                ),
                responses_saved=False,
            )
        else:
            message = self._error_recovery_body(
                _p(
                    "early_exit_error_lucid",
                    "We will return you to your panel in a few seconds.",
                ),
                responses_saved=True,
            )
        return exit_domain.ErrorRecoveryPresentation(
            message=message,
            failure_message=_p(
                "early_exit_error_lucid",
                "We could not return you to your panel. Please try again. If this "
                "keeps happening, contact your panel provider.",
            ),
            button_label=_p(
                "early_exit_error_lucid",
                "Return to your panel",
            ),
            destination_url=external_submit_url,
            auto_redirect_delay_ms=5000,
        )

    def prepare_error_recovery(self, participant) -> None:
        """Record Lucid termination details before the browser handoff."""
        self.record_error_termination(participant.assignment_id)

    def record_error_termination(self, assignment_id, reason="error-page_route"):
        """Record Lucid's error-page termination details for an assignment."""
        self.set_termination_details(assignment_id, reason)

    def early_exit_allowed(self, participant) -> bool:
        """Allow Lucid termination regardless of PsyNet's reward threshold."""
        return True

    def set_termination_details(self, rid, reason):
        self.lucidservice.set_termination_details(rid, reason)

    def get_config_entry(self, key):
        lucid_recruitment_config = json.loads(
            self.config.get("lucid_recruitment_config")
        )

        return lucid_recruitment_config.get(key)

    @staticmethod
    def requested_assignment_id(request):
        """Return the Lucid RID that a request names.

        The RID may come from ``assignmentId``, ``RID`` or the part of
        ``unique_id`` after the colon. Not from ``participant_id``: it is
        sequential, and the page this request renders shows the participant's
        RID.

        Parameters
        ----------
        request : flask.Request
            The incoming request.

        Returns
        -------
        str
            The RID.

        Raises
        ------
        ValueError
            If the request names no RID or ``unique_id`` is malformed.
        LucidIdentifierMismatch
            If the supplied identifiers name different RIDs.
        """
        candidates = {
            "assignmentId": request.values.get("assignmentId"),
            "RID": request.values.get("RID"),
        }
        unique_id = request.values.get("unique_id")
        if unique_id is not None:
            worker_id, colon, unique_id_rid = unique_id.partition(":")
            if not (worker_id and colon and unique_id_rid):
                raise ValueError("unique_id must have the form 'worker_id:RID'.")
            candidates["unique_id"] = unique_id_rid

        supplied = {key: value for key, value in candidates.items() if value}
        if not supplied:
            raise ValueError("The request names no Lucid RID.")
        if len(set(supplied.values())) > 1:
            raise LucidIdentifierMismatch(
                f"The request names different Lucid RIDs: {sorted(supplied)}."
            )
        return next(iter(supplied.values()))

    def get_participant(self, assignment_id):
        """Return the participant with this Lucid RID, or ``None``.

        Parameters
        ----------
        assignment_id : str
            The Lucid RID, as returned by :meth:`requested_assignment_id`.

        Returns
        -------
        Participant or None
            The participant, or ``None`` if no participant has this RID.

        Raises
        ------
        MultipleResultsFound
            If several participants have this RID.
        """
        try:
            return Participant.query.filter_by(assignment_id=assignment_id).one()
        except NoResultFound:
            logger.warning(
                f"No Participant for Lucid RID '{assignment_id}' found. "
                "This can happen when users are terminated before completing recruitment "
                "(e.g., mobile detection, wrong browser, or other early termination)."
            )
            return None

    @property
    def termination_time_in_s(self):
        return self.get_config_entry("termination_time_in_s")

    @property
    def inactivity_timeout_in_s(self):
        return self.get_config_entry("inactivity_timeout_in_s")

    @property
    def no_focus_timeout_in_s(self):
        return self.get_config_entry("no_focus_timeout_in_s")

    @property
    def aggressive_no_focus_timeout_in_s(self):
        return self.get_config_entry("aggressive_no_focus_timeout_in_s")

    @property
    def initial_response_within_s(self):
        return self.get_config_entry("initial_response_within_s")

    def change_lucid_status(self, status):
        _check_external_call_allowed()
        survey_number = self.current_survey_number()
        self.lucidservice.change_status(survey_number, status)
        latest_status = LucidStatus.query.order_by(LucidStatus.id.desc()).first()
        if latest_status is not None:
            latest_status.status = status
        _commit_external_call_state()


class DevLucidRecruiter(DevRecruiter, BaseLucidRecruiter):
    """
    Development recruiter for the Lucid Marketplace.

    It runs the Lucid recruiter's code against :class:`~psynet.lucid.DevLucidService`,
    which logs survey requests instead of sending them, so no survey is
    created on Lucid, even in a live deployment.
    """

    nickname = "dev-lucid-recruiter"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ad_url = (
            f"http://localhost.cap:5000/ad?recruiter={self.nickname}&RID=[%RID%]"
        )

    def _create_lucid_service(self, recruitment_config):
        return DevLucidService(recruitment_config, exp_config=self.config)

    def open_recruitment(self, n=1):
        """Open a simulated Lucid survey, saying that nothing was created."""
        response = super().open_recruitment(n=n)
        if n <= 0:
            return response
        response["message"] = "Lucid survey simulated; nothing was created on Lucid"
        return response

    def get_status(self, submissions=None) -> LucidRecruitmentStatus:
        survey_number = DevLucidService.SURVEY_NUMBER
        return LucidRecruitmentStatus(
            recruiter_name=self.nickname,
            participant_status_counts={},
            study_id=survey_number,
            study_status="DEV-LUCID",
            study_cost=0,
            survey_sid=DevLucidService.SURVEY_SID,
            survey_number=survey_number,
            total_completes=0,
            total_entrants=0,
            total_screens=0,
            currency="€",
            completion_loi=0,
            drop_off_rate=0,
            conversion_rate=0,
            incidence_rate=0,
            cost_per_survey=0,
            payment_per_hour=0,
            earnings_per_click=0,
            system_conversion=0,
            termination_loi=0,
            last_complete_date=None,
            exchange_rate=0,
            config={},
        )


class MockLucidRecruiter(MockRecruiter, BaseLucidRecruiter):
    nickname = "mocklucid"

    def __init__(self, *args, **kwargs):
        if len(kwargs) == 0:
            recruitment_config = json.loads(
                get_config().get("lucid_recruitment_config")
            )
        else:
            recruitment_config = kwargs.get("config")
        self.survey_number = recruitment_config.get("survey_number")
        self.survey_sid = recruitment_config.get("survey_sid")

        if len(kwargs) == 0:
            BaseLucidRecruiter.__init__(self, *args, **kwargs)
        else:
            if "id" not in recruitment_config:
                recruitment_config["id"] = f"{self.survey_sid}-{self.survey_number}"
            self.config = {
                "lucid_recruitment_config": json.dumps(recruitment_config),
            }
            config = get_config()

            self.lucidservice = LucidService(
                api_key=config.get("lucid_api_key"),
                sha1_hashing_key=config.get("lucid_sha1_hashing_key"),
                exp_config=config,
                recruitment_config=recruitment_config,
            )
            self.store = RedisStore()

    def register_study(self, **kwargs):
        self._record_current_survey_number(self.survey_number)
        self._record_survey_sid(self.survey_sid)


class LucidRecruiter(BaseLucidRecruiter):
    """
    The production Lucid recruiter.
    Recruit participants from the Lucid Marketplace.
    """

    nickname = "lucid-recruiter"

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.ad_url = f"{get_base_url()}/ad?recruiter={self.nickname}&RID=[%RID%]"


def get_lucid_country_language_id(country_tag, language_tag, service=None):
    assert len(country_tag) == 2, "Country tag must be 2 characters long."
    assert country_tag.isupper(), "Country tag must be uppercase."
    assert len(language_tag) == 3, "Language tag must be 3 characters long."
    assert language_tag.isupper(), "Language tag must be uppercase."

    if service is None:
        service = get_lucid_service()
    lookup = service.get_lucid_country_language_lookup()
    selection = lookup.query(
        "country_tag == @country_tag and language_tag == @language_tag"
    )
    if len(selection) == 0:
        pd.set_option("display.max_rows", None)
        raise ValueError(
            f"Could not find country language ID for {country_tag} and {language_tag}. Pick from these:\n{lookup}"
        )
    return selection.iloc[0]["Id"]


def get_lucid_settings(
    lucid_recruitment_config_path,
    termination_time_in_s: int,
    bid_incidence=66,
    collects_pii=False,
    inactivity_timeout_in_s=120,
    no_focus_timeout_in_s=60,
    aggressive_no_focus_timeout_in_s=3,
    initial_response_within_s=180,
    debug_recruiter=False,
):
    """
    Parameters
    ----------
    lucid_recruitment_config_path: str, path to the Lucid recruitment config.

    termination_time_in_s: int, maximal time a participant can spend on the experiment. If this time is exceeded,
        the participant is terminated via the front-end. If the participant has closed the tab, the recruiter
        clock terminates them one minute later instead.

    bid_incidence: int
        Default 66, the bid incidence. Bid incidence is the number of completes/(number of completes +
        participants who did not pass the qualifications). It is a percentage, so if you expect 66% of the participants
        to pass the qualifications, set it to 66. Set it to a realistic value, but as high as possible.

    collects_pii: bool, default False, whether the survey collects personally identifiable information.

    inactivity_timeout_in_s: int, default 120, the inactivity timeout in seconds. If the participant is inactive for
        this amount of time, the participant is terminated via the front-end. Inactive means that the participant does
        not interact with the page (i.e., no ["click", "keypress", "load", "mousedown", "mousemove", "touchstart"]).

    no_focus_timeout_in_s: int, default 60, the no focus timeout in seconds. If the participant moves the mouse outside
        the window or opens another tab, the participant is terminated via the front-end after this amount of time.

    aggressive_termination_on_no_focus: int, default 3, this the same setting as `no_focus_timeout_in_s`, but it is
        only used for aggressive in the consent page, since many participants are lost there.

    initial_response_within_s: int, default 180 seconds (3 minutes). If the participant does not proceed to the consent
        within this time, the participant is terminated via the backend-end.

    debug_recruiter: bool, default False, whether ``psynet debug local`` uses ``dev-lucid-recruiter``, which
        simulates Lucid survey requests instead of sending them. This is useful for local testing. Remote debug deployments
        such as ``psynet debug ssh`` still use the real Lucid recruiter.

    """

    with open(lucid_recruitment_config_path, "r") as f:
        lucid_recruitment_config = json.load(f)

    if termination_time_in_s is not None:
        lucid_recruitment_config["termination_time_in_s"] = termination_time_in_s

    lucid_recruitment_config["survey"]["BidIncidence"] = bid_incidence
    lucid_recruitment_config["survey"]["CollectsPII"] = collects_pii
    lucid_recruitment_config["inactivity_timeout_in_s"] = inactivity_timeout_in_s
    lucid_recruitment_config["no_focus_timeout_in_s"] = no_focus_timeout_in_s
    lucid_recruitment_config["aggressive_no_focus_timeout_in_s"] = (
        aggressive_no_focus_timeout_in_s
    )
    lucid_recruitment_config["initial_response_within_s"] = initial_response_within_s

    lucid_recruitment_config = json.dumps(lucid_recruitment_config)

    settings = {
        "recruiter": "LucidRecruiter",
        "lucid_recruitment_config": lucid_recruitment_config,
        "currency": "EUR",
        "show_reward": False,
    }
    if debug_recruiter:
        settings["debug_recruiter"] = "DevLucidRecruiter"
    return settings


class GenericRecruiter(
    PsyNetRecruiterMixin, PsyNetExitPageMixin, dallinger.recruiters.CLIRecruiter
):
    """
    An improved version of Dallinger's Hot-Air Recruiter.
    """

    nickname = "generic"
    # Generic recruitment has no platform to pay through, so any figure PsyNet
    # showed would be one the experimenter has to disburse by hand.
    shows_reward_by_default = False
    supports_max_concurrent_participants = True

    def has_external_bonus_payment(self) -> bool:
        """Generic/local recruitment does not pay through an external platform."""
        return False

    def recruit(self, n=1):
        return []

    def exit_response(self, experiment, participant):
        from psynet.timeline import Page

        message = experiment.render_exit_message(participant)

        if message is None:
            raise ValueError(
                "experiment.render_exit_message returned None. Did you forget to use 'return'?"
            )

        elif isinstance(message, Page):
            raise ValueError(
                "Sorry, you can't return a Page from experiment.render_exit_message."
            )

        elif message == "default_exit_message":
            return super().exit_response(experiment, participant)

        elif isinstance(message, Markup):
            html = message

        elif isinstance(message, str):
            html = Markup(dominate.tags.p(message).render())

        elif isinstance(message, dominate.dom_tag.dom_tag):
            html = Markup(message.render())

        else:
            raise ValueError(
                f"Invalid value of experiment.render_exit_message: {message}. "
                "You should return a string, a markupsafe.Markup string, or an HTML specification created using dominate tags "
                "(see https://pypi.org/project/dominate/)."
            )

        return render_template_with_translations("custom_html.html", html=html)

    def open_recruitment(self, n=1):
        res = super().open_recruitment(n=n)

        # Hide the Dallinger logs advice, because the advice doesn't work for SSH deployment
        res["message"] = re.sub(
            "Open the logs for this experiment.*", "", res["message"]
        )
        res["message"] = re.sub(
            ".*in the logs for subsequent recruitment URLs\\.", "", res["message"]
        )

        return res

    def notify_duration_exceeded(self, participants, reference_time):
        """
        The participant has been working longer than the time defined in
        the "duration" config value.
        """
        _abandon_overdue_participants(participants)
