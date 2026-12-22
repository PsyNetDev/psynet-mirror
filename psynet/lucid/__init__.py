"""Client for the Lucid (Cint) Marketplace API used by the Lucid recruiters.

:class:`LucidService` wraps the HTTP API. :class:`DevLucidService` simulates
it for ``dev-lucid-recruiter``, so the server never sends that recruiter's
requests to Lucid. That guarantee depends on every Lucid HTTP request going through
:meth:`LucidService._request`, which the development service overrides to
raise. Don't call ``requests`` directly from new service methods; if
``dev-lucid-recruiter`` needs a new call, simulate it in
:class:`DevLucidService`.
"""

import json
import os.path
import time
from datetime import datetime, timedelta
from functools import cached_property
from typing import List

import pandas as pd
import requests
from dallinger import db
from dallinger.db import session
from sqlalchemy import Column, DateTime, func
from sqlalchemy.orm.exc import MultipleResultsFound, NoResultFound

from psynet import deployment_info
from psynet.data import SQLBase, SQLMixin, register_table
from psynet.db import _check_external_call_allowed, _commit_external_call_state
from psynet.field import PythonObject
from psynet.log import bold, error, success, warning
from psynet.utils import get_config, get_logger

__module__ = "psynet.lucid"
logger = get_logger()


class LucidServiceException(Exception):
    """Custom exception type"""


# Lucid Recruiter
@register_table
class LucidSubmissions(SQLBase, SQLMixin):
    __tablename__ = "lucid_submissions"

    # These fields are removed from the database table as they are not needed.
    failed = None
    failed_reason = None
    time_of_death = None
    vars = None

    response = Column(PythonObject)
    timestamp = Column(DateTime, server_default=func.now())

    # to dict
    def get(self):
        return self.response


class LucidService(object):
    """Facade for Lucid Marketplace services provided via its HTTP API."""

    RATE_LIMIT_KEY = "last_rate_limit"
    #: Connect and read timeouts in seconds for Lucid exit and session-lookup requests.
    EXIT_REQUEST_TIMEOUT = (10, 30)
    #: Lucid client response code for a completed respondent (RIS=10).
    COMPLETE_CLIENT_STATUS = 10
    #: Retries and delay in seconds for transient 404 responses on completion.
    COMPLETE_404_MAX_RETRIES = 1
    COMPLETE_404_RETRY_DELAY_S = 1.0
    #: Minimum interval in seconds between uncached /sessions refreshes.
    MIN_UNCACHED_REFRESH_INTERVAL_S = 5.0

    def __init__(
        self,
        api_key,
        sha1_hashing_key,
        exp_config,
        recruitment_config,
        max_wait_secs=0,
        default_locale="eng_gb",
    ):
        self.api_key = api_key
        self.sha1_hashing_key = sha1_hashing_key
        self.exp_config = exp_config
        self.recruitment_config = recruitment_config
        self.max_wait_secs = max_wait_secs
        self.headers = {
            "Content-type": "application/json",
            "Authorization": api_key,
            "Accept": "text/plain",
        }
        self.default_locale = default_locale

    @staticmethod
    def _check_response(response):
        if not response.ok:
            raise LucidServiceException(
                f"Lucid API request failed: {response.status_code} {response.reason} "
                f"for {response.request.method} {response.url}\n"
                f"Response body: {response.text[:1000]}"
            )

    def _request(self, method, url, **kwargs):
        """Send an HTTP request to Lucid. Every Lucid API call goes through here."""
        return requests.request(method, url, **kwargs)

    @property
    def request_base_url_v1(self):
        return "https://api.samplicio.us/Demand/v1"

    @property
    def request_base_url_v2_beta(self):
        return "https://api.samplicio.us/demand/v2-beta"

    @classmethod
    def log(cls, text):
        logger.info(f"LUCID RECRUITER: {text}")

    def create_survey(
        self,
        publish_experiment,
        bid_length_of_interview,
        live_url,
        name,
        quota,
        quota_cpi,
    ):
        """
        Create a survey and return a dict with its properties.
        """
        from dallinger.recruiters import handle_and_raise_recruitment_error

        params = {
            "BidLengthOfInterview": bid_length_of_interview,
            "ClientSurveyLiveURL": live_url,
            "Quota": quota,
            "QuotaCPI": quota_cpi,
            "SurveyName": name,
            "TestRedirectURL": live_url,
        }

        # Apply survey configuration from 'lucid_recruitment_config.json' file.
        survey_data = self.recruitment_config["survey"]
        survey_status_code = "01"
        if deployment_info.read("mode") == "live" and publish_experiment:
            survey_status_code = "03"
        survey_data["SurveyStatusCode"] = survey_status_code

        request_data = json.dumps({**params, **survey_data})
        response = self._request(
            "post",
            f"{self.request_base_url_v1}/Surveys/Create",
            data=request_data,
            headers=self.headers,
        )
        response_data = response.json()

        if "Survey" not in response_data:
            handle_and_raise_recruitment_error(
                LucidServiceException(
                    f"LUCID: Survey was missing in response data from request to create survey. Full response data: {response_data}"
                )
            )

        if (
            "SurveySID" not in response_data["Survey"]
            or "SurveyNumber" not in response_data["Survey"]
        ):
            handle_and_raise_recruitment_error(
                LucidServiceException(
                    f"LUCID: SurveySID/SurveyNumber was missing in response data from request to create survey. Full response data: {response_data}"
                )
            )
        self.log(
            f"Survey with number {response_data['Survey']['SurveyNumber']} created successfully."
        )

        return response_data["Survey"]

    @cached_property
    def currency(self):
        return self._request(
            "get",
            f"{self.request_base_url_v2_beta}/business-units",
            headers=self.headers,
        ).json()["result"][0]["currency_code"]

    def remove_default_qualifications_from_survey(self, survey_number):
        """Remove default qualifications from a survey."""
        from dallinger.recruiters import handle_and_raise_recruitment_error

        qualifications = [
            {
                "Name": "ZIP",
                "QuestionID": 45,
                "LogicalOperator": "OR",
                "NumberOfRequiredConditions": 0,
                "IsActive": False,
                "Order": 2,
                "PreCodes": [],
            },
            {
                "Name": "STANDARD_HHI_US",
                "QuestionID": 14785,
                "LogicalOperator": "OR",
                "NumberOfRequiredConditions": 0,
                "IsActive": False,
                "Order": 6,
                "PreCodes": [],
            },
            {
                "Name": "ETHNICITY",
                "QuestionID": 113,
                "LogicalOperator": "OR",
                "NumberOfRequiredConditions": 0,
                "IsActive": False,
                "Order": 5,
                "PreCodes": [],
            },
            {
                "Name": "GENDER",
                "QuestionID": 43,
                "LogicalOperator": "OR",
                "NumberOfRequiredConditions": 0,
                "IsActive": False,
                "Order": 3,
                "PreCodes": [],
            },
            {
                "Name": "HISPANIC",
                "QuestionID": 47,
                "LogicalOperator": "OR",
                "NumberOfRequiredConditions": 0,
                "IsActive": False,
                "Order": 4,
                "PreCodes": [],
            },
        ]

        for qualification in qualifications:
            request_data = json.dumps(qualification)
            response = self._request(
                "put",
                f"{self.request_base_url_v1}/SurveyQualifications/Update/{survey_number}",
                data=request_data,
                headers=self.headers,
            )

            if not response.ok:
                handle_and_raise_recruitment_error(
                    LucidServiceException(
                        f"LUCID: Error removing default qualifications. Status returned: {response.status_code}, reason: {response.reason}"
                    )
                )

        self.log("Removed default qualifications from survey.")

    def add_qualifications_to_survey(self, survey_number):
        """Add platform and browser specific qualifications to a survey."""
        from dallinger.recruiters import handle_and_raise_recruitment_error

        qualifications = self.recruitment_config.get("qualifications")
        if qualifications is None:
            self.log("No qualifications added to survey.")
            return

        for qualification in qualifications:
            request_data = json.dumps(qualification)
            response = self._request(
                "post",
                f"{self.request_base_url_v1}/SurveyQualifications/Create/{survey_number}",
                data=request_data,
                headers=self.headers,
            )

            if not response.ok:
                handle_and_raise_recruitment_error(
                    LucidServiceException(
                        f"LUCID: Error adding qualifications. Status returned: {response.status_code}, reason: {response.reason}"
                    )
                )

        if qualifications:
            self.log("Added qualifications to survey.")

    def get_qualifications(self, survey_number):
        url = f"https://api.samplicio.us/Demand/v1/SurveyQualifications/BySurveyNumber/{survey_number}"
        response = self._request("get", url, headers=self.headers)
        assert response.status_code == 200
        return response.json()["Qualifications"]

    def can_be_terminated(self, lucid_rid):
        if (
            datetime.now() - lucid_rid.registered_at
        ).total_seconds() <= self.recruitment_config["termination_time_in_s"]:
            return False

        participant = lucid_rid.resolve_participant()
        return participant is not None and participant.progress == 0

    def time_until_termination_in_s(self, rid):
        lucid_rid = get_lucid_rid(rid)

        if lucid_rid.terminated_at is not None:
            return 0

        termination_time_in_s = self.recruitment_config["termination_time_in_s"]

        if self.can_be_terminated(lucid_rid):
            return 0
        else:
            time_until_termination_in_s = termination_time_in_s - int(
                (datetime.now() - lucid_rid.registered_at).total_seconds()
            )
            return time_until_termination_in_s

    def send_complete_request(self, rid):
        return self.send_exit_request(rid, 10)

    def send_terminate_request(self, rid):
        return self.send_exit_request(rid, 20)

    def generate_submit_url(self, ris=None, rid=None):
        if ris is None or rid is None:
            raise RuntimeError(
                "Error generating 'submit_url': Both 'ris' and 'rid' need to be provided!"
            )
        submit_url = "https://samplicio.us/s/ClientCallBack.aspx"
        submit_url += f"?RIS={ris}"
        submit_url += f"&RID={rid}&"
        submit_url += f"hash={self.sha1_hash(submit_url)}"
        return submit_url

    def send_exit_request(self, rid, ris):
        redirect_url = self.generate_submit_url(ris=ris, rid=rid)
        self.log(
            f"Sending exit request for respondent with RID '{rid}' using redirect URL '{redirect_url}'."
        )
        return self._request("get", redirect_url, timeout=self.EXIT_REQUEST_TIMEOUT)

    def _resolve_survey_number(self, survey_number=None):
        """Return ``survey_number`` or look it up from the active experiment's recruiter."""
        if survey_number is not None:
            return survey_number
        from psynet.experiment import get_experiment

        exp = get_experiment()
        recruiter = getattr(exp, "recruiter", None)
        if recruiter is None or not hasattr(recruiter, "current_survey_number"):
            return None
        return recruiter.current_survey_number()

    @staticmethod
    def _find_client_status_in_submissions(submissions, rid):
        if not submissions:
            return None
        for entry in submissions:
            if entry.get("respondent_id") == rid:
                return entry.get("client_status")
        return None

    @staticmethod
    def _mark_completed(lucid_rid, client_status=None):
        """Record local completion on ``lucid_rid`` and commit immediately."""
        lucid_rid.completed_at = datetime.now()
        if client_status is not None:
            lucid_rid.lucid_status_code = client_status
        _commit_external_call_state()

    def _get_respondent_client_status(self, rid, survey_number=None):
        """Look up a respondent's recorded ``client_status`` from Lucid.

        Checks cached submissions first to avoid unnecessary API calls when
        Lucid already reported completion, and falls back to an uncached
        refresh if needed. Returns the client status code if found, or ``None``
        if the survey number is unavailable, the respondent is not present, or
        the lookup fails.
        """
        try:
            survey_number = self._resolve_survey_number(survey_number)
            if survey_number is None:
                logger.warning(
                    "LUCID RECRUITER: Cannot reconcile completion for RID '%s': "
                    "current survey number is unavailable.",
                    rid,
                )
                return None

            cached_submissions = self.get_submissions(survey_number, use_cache=True)
            if cached_submissions is None:
                return None
            cached_status = self._find_client_status_in_submissions(
                cached_submissions, rid
            )
            if cached_status == self.COMPLETE_CLIENT_STATUS:
                return cached_status

            submissions = self.get_submissions(survey_number, use_cache=False)
            return self._find_client_status_in_submissions(submissions, rid)
        except Exception as err:
            logger.warning(
                "LUCID RECRUITER: Failed to look up Lucid status for RID '%s' "
                "during completion reconciliation: %s",
                rid,
                err,
            )
            return None

    def complete_respondent(self, rid, survey_number=None):
        _check_external_call_allowed()
        lucid_rid = get_lucid_rid(rid)

        if lucid_rid.completed_at is not None or lucid_rid.terminated_at is not None:
            self.log(
                "Completion canceled. Respondent already completed or terminated survey."
            )
            return

        response = self.send_complete_request(rid)
        if response.status_code == 404:
            for attempt in range(self.COMPLETE_404_MAX_RETRIES):
                self.log(
                    f"Completion returned status code 404 for RID '{rid}' "
                    f"(attempt {attempt + 1}/{self.COMPLETE_404_MAX_RETRIES + 1}). "
                    "Retrying completion request."
                )
                if self.COMPLETE_404_RETRY_DELAY_S > 0:
                    time.sleep(self.COMPLETE_404_RETRY_DELAY_S)
                response = self.send_complete_request(rid)
                if response.status_code != 404:
                    break

        if response.ok:
            self._mark_completed(lucid_rid)
            self.log("Respondent completed successfully.")
        elif response.status_code == 403:
            self.log(
                f"Completion returned status code 403 for RID '{rid}'. "
                "Likely already completed via browser redirect. "
                "Marking as completed locally."
            )
            self._mark_completed(lucid_rid)
        elif response.status_code == 404:
            client_status = (
                lucid_rid.lucid_status_code
                if lucid_rid.lucid_status_code == self.COMPLETE_CLIENT_STATUS
                else self._get_respondent_client_status(
                    rid, survey_number=survey_number
                )
            )
            if client_status == self.COMPLETE_CLIENT_STATUS:
                self.log(
                    f"Completion returned status code 404 for RID '{rid}', "
                    f"but Lucid already reports client status {client_status} (Complete). "
                    "Marking as completed locally."
                )
                self._mark_completed(lucid_rid, client_status=client_status)
            else:
                logger.warning(
                    "LUCID RECRUITER: Error completing respondent (RID '%s'): "
                    "%s %s (Lucid client status: %s).",
                    rid,
                    response.status_code,
                    response.reason,
                    client_status,
                )
        else:
            self.log(
                f"Error completing respondent (RID '{rid}'): "
                f"{response.status_code} {response.reason}"
            )

    def set_termination_details(self, rid, reason=None, details=None):
        lucid_rid = get_lucid_rid(rid)
        lucid_rid.terminated_at = datetime.now()
        lucid_rid.termination_reason = reason
        lucid_rid.termination_details = details

    def terminate_respondent(self, rid, reason, details=None):
        _check_external_call_allowed()
        lucid_rid = get_lucid_rid(rid)

        if lucid_rid.completed_at is None and lucid_rid.terminated_at is None:
            response = self.send_terminate_request(rid)
            if response.ok:
                self.set_termination_details(rid, reason, details)
                _commit_external_call_state()
                self.log("Respondent terminated successfully.")
            else:
                if response.status_code == 403:
                    self.log(
                        f"Termination returned status code 403 for RID '{rid}'. "
                        "Likely already terminated via redirect or rejected early "
                        "(e.g., mobile/browser detection). Marking as terminated locally."
                    )
                    self.set_termination_details(rid, reason, details)
                    _commit_external_call_state()
                elif response.status_code == 400:
                    self.log(
                        f"Termination returned status code 400 for RID '{rid}'. "
                        "Likely RID was never activated on Lucid (very early termination). "
                        "Marking as terminated locally."
                    )
                    self.set_termination_details(rid, reason, details)
                    _commit_external_call_state()
                else:
                    self.log(
                        f"Error terminating respondent (RID '{rid}'): "
                        f"{response.status_code} {response.reason}"
                    )
        else:
            self.log(
                "Termination canceled. Respondent has already completed or terminated the survey."
            )

    def sha1_hash(self, url):
        """
        To allow for secure callbacks to Lucid Marketplace a hash needs to be appended to the URL
        which is used to e.g. terminate a participant or trigger a successful 'complete'.
        The algorithm for the generation of the SHA1 hash function makes use of a secret key
        which is provided by Lucid. The implementation below was taken from
        https://hash.lucidhq.engineering/submit/
        """
        import base64
        import hashlib
        import hmac

        encoded_key = self.sha1_hashing_key.encode("utf-8")
        encoded_URL = url.encode("utf-8")
        hashed = hmac.new(encoded_key, msg=encoded_URL, digestmod=hashlib.sha1)
        digested_hash = hashed.digest()
        base64_encoded_result = base64.b64encode(digested_hash)
        return (
            base64_encoded_result.decode("utf-8")
            .replace("+", "-")
            .replace("/", "_")
            .replace("=", "")
        )

    def _lookback_timestamp(self, days_lookback):
        timestamp_format = "%Y-%m-%dT%H:%M:%SZ"
        now = datetime.now()
        return (now - timedelta(days=days_lookback)).strftime(timestamp_format)

    def get_submissions(self, survey_number, days_lookback=90, use_cache=True):
        """Fetch respondent sessions for ``survey_number`` from Lucid.

        When ``use_cache=True`` (the default), returns the most recent
        ``LucidSubmissions`` snapshot if it is less than 5 minutes old.
        When ``use_cache=False``, bypasses the 5-minute freshness cache to
        fetch fresh data, while still returning cached submissions if an active
        ``429`` rate-limit backoff window is in effect or if a snapshot was
        already fetched within ``MIN_UNCACHED_REFRESH_INTERVAL_S`` seconds.
        """
        assert days_lookback <= 90
        _check_external_call_allowed()
        from datetime import datetime, timedelta

        from dallinger.db import redis_conn

        from psynet.experiment import get_experiment

        # Check if there are submissions in the last 5 minutes
        n_minutes = 5
        if use_cache:
            n_minutes_ago = datetime.now() - timedelta(minutes=n_minutes)
            recent_submissions = (
                session.query(LucidSubmissions)
                .filter(LucidSubmissions.timestamp >= n_minutes_ago)
                .order_by(LucidSubmissions.timestamp.desc())
                .all()
            )

            if recent_submissions:
                last_submission = recent_submissions[0]
                return last_submission.get()

        # Perform API call if no recent submissions
        exp = get_experiment()
        cached_submissions = exp.get_last_n_from_class(LucidSubmissions, limit=1)

        if (
            not use_cache
            and len(cached_submissions) > 0
            and isinstance(cached_submissions[0].timestamp, datetime)
            and (datetime.now() - cached_submissions[0].timestamp).total_seconds()
            < self.MIN_UNCACHED_REFRESH_INTERVAL_S
        ):
            self.log("Using recently fetched submissions")
            return cached_submissions[0].get()

        last_rate_limit = redis_conn.get(self.RATE_LIMIT_KEY)
        if len(cached_submissions) > 0 and last_rate_limit is not None:
            last_rate_limit = datetime.fromisoformat(last_rate_limit.decode("utf-8"))
            if (datetime.now() - last_rate_limit).total_seconds() <= n_minutes * 60:
                self.log("Using cached submissions")
                return cached_submissions[0].get()

        entry_date_after = self._lookback_timestamp(days_lookback)
        url = f"{self.request_base_url_v2_beta}/sessions?survey_id={survey_number}&entry_date_after={entry_date_after}"
        response = self._request(
            "get", url, headers=self.headers, timeout=self.EXIT_REQUEST_TIMEOUT
        )
        if response.ok:
            submissions = LucidSubmissions(response=response.json()["sessions"])
            db.session.add(submissions)
            _commit_external_call_state()
            return submissions.get()
        if response.status_code == 429:
            if last_rate_limit is None:
                exp.notifier.notify(
                    f"""
                    API rate limit reached on url: {url}. Status code: {response.status_code}.
                    This might indicate too many Lucid experiments are running in parallel.
                    The rate limit may lead to slower termination times.
                    This warning will no longer be shown.
                    """
                )
            redis_conn.set(self.RATE_LIMIT_KEY, datetime.now().isoformat())
        return None

    def get_lucid_country_language_lookup(self):
        url = "https://api.samplicio.us/Lookup/v1/BasicLookups/BundledLookups/CountryLanguages"
        response = self._request("get", url, headers=self.headers)
        self._check_response(response)
        lookup = pd.DataFrame(response.json()["AllCountryLanguages"])
        codes = lookup.Code.apply(lambda x: x.split("-"))
        names = lookup.Name.apply(lambda x: x.split("-"))
        lookup["language_tag"] = codes.apply(lambda x: x[0].strip())
        lookup["country_tag"] = codes.apply(lambda x: x[1].strip())
        lookup["language_name"] = names.apply(lambda x: x[0].strip())
        lookup["country_name"] = names.apply(lambda x: x[1].strip())
        return lookup[
            ["language_tag", "country_tag", "language_name", "country_name", "Id"]
        ]

    def _get_question_field(self, question_id, field, locale=None):
        if locale is None:
            locale = self.default_locale
        url = f"{self.request_base_url_v2_beta}/questions?id={question_id}&locale={locale}&fields={field}"
        response = self._request("get", url, headers=self.headers)
        self._check_response(response)
        result = response.json()["result"]
        assert len(result) > 0, (
            f"No question with id {question_id} found for locale {locale}."
        )
        return result

    def get_answer_options(self, question_id, locale=None):
        field = "question_options"
        result = self._get_question_field(question_id, field, locale)
        return pd.DataFrame(result[0][field])

    def get_question_name(self, question_id, locale=None):
        field = "question_text"
        result = self._get_question_field(question_id, field, locale)
        return result[0][field]

    default_fields = [
        "create_date",
        "name",
        "status",
        "total_completes",
        "expected_completes",
        "total_screens",
        "locale",
    ]

    def list_studies(
        self, allowed_statuses=None, n=200, fields=None, order_by="create_date"
    ):
        url = f"{self.request_base_url_v2_beta}/surveys"
        if fields is None:
            fields = self.default_fields
        fields_str = ",".join(fields)
        url += f"?fields={fields_str}&page_size={n}&order_by={order_by}"
        if allowed_statuses is not None:
            url += f"&status={','.join(allowed_statuses)}"
        response = self._request("get", url, headers=self.headers)
        self._check_response(response)
        return response.json()["result"]

    def _get_survey_fields(self, survey_number, fields):
        fields_str = ",".join(fields)
        url = f"{self.request_base_url_v2_beta}/surveys?id={survey_number}&fields={fields_str}"
        response = self._request("get", url, headers=self.headers)
        self._check_response(response)
        result = response.json()["result"]
        assert len(result) > 0, f"No survey with id {survey_number} found."
        return [result[0][field] for field in fields]

    def get_survey_status(self, survey_number):
        return self._get_survey_fields(survey_number, ["status"])[0]

    def get_summary(self, survey_number, days_lookback=60):
        entry_date_after = self._lookback_timestamp(days_lookback)
        url = f"{self.request_base_url_v2_beta}/sessions/statistics?survey_id={survey_number}&entry_date_after={entry_date_after}"
        response = self._request("get", url, headers=self.headers)
        self._check_response(response)
        stats = response.json()["statistics"]

        (
            status,
            last_complete_date,
            total_screens,
            total_completes,
        ) = self._get_survey_fields(
            survey_number,
            ["status", "last_complete_date", "total_screens", "total_completes"],
        )

        cost = stats["cost"]

        return {
            "cost": cost["amount"],
            "currency": cost["currency_code"],
            "exchange_rate": cost["exchange_rate"],
            "epc": stats["earnings_per_click"],
            "completion_loi": stats["median_length_of_interview"],
            "termination_loi": stats["system_conversion"],
            "system_conversion": stats["system_conversion"],
            "status": status,
            "last_complete_date": last_complete_date,
            "total_entrants": stats["total_entrants"],
            "total_screens": total_screens,
            "total_completes": total_completes,
            "recruitment_config": self.recruitment_config,
        }

    def change_status(self, survey_number, new_status):
        """
        Change the status of a survey.
        The status can be one of the following:
        - awarded (created and only available within your account to adjust)
        - live (available for Suppliers to send respondents to)
        - pending (pausing the Survey in order_by to fix or adjust the Survey or pause the influx of fielding)
        - paused (the Survey is paused and not available for Suppliers to send respondents to)
        - complete (the Survey is finished fielding)
        - archived (Survey deleted)
        Parameters
        ----------
        survey_number: int
        new_status: str

        Returns
        -------

        """
        from psynet.recruiters import BaseLucidRecruiter

        assert new_status in BaseLucidRecruiter.survey_codes

        result = self._patch_survey(survey_number, {"status": new_status})
        logger.info(f"Experiment {survey_number} is set to status: {new_status}")
        return result

    def get_survey_quantity_and_completes(self, survey_number):
        """Return the survey's total quota (``quantity``) and its completes so far."""
        quantity, completes = self._get_survey_fields(
            survey_number, ["quantity", "total_completes"]
        )
        return quantity, completes

    def set_survey_quantity(self, survey_number, quantity):
        """Set the survey's total quota without changing its status.

        Lucid stops sending new entrants once the total quota has no completes
        remaining. Unlike a status change, the survey stays ``live``, so
        respondents already in it are not returned as Survey Closed. Cint
        documents this as the way to pause a survey.
        """
        result = self._patch_survey(survey_number, {"quantity": quantity})
        logger.info(f"Survey {survey_number} total quota is set to {quantity}.")
        return result

    def _patch_survey(self, survey_number, data):
        url = f"{self.request_base_url_v2_beta}/surveys/{survey_number}"
        response = self._request(
            "patch", url, data=json.dumps(data), headers=self.headers
        )
        self._check_response(response)
        return response.json()

    def reconcile(self, survey_number, rid: List[str]):
        assert self.get_survey_status(survey_number) == "complete", (
            "Survey must be complete to reconcile."
        )
        url = f"https://api.samplicio.us/Demand/v1/Surveys/Reconcile/{survey_number}"
        data = json.dumps({"ResponseIDs": rid})
        headers = {
            **self.headers,
            "Content-type": "application/json",
            "Accept": "text/plain",
        }
        response = self._request("post", url, data=data, headers=headers)
        self._check_response(response)
        return response.json()

    def get_questions(self, standard: bool = True, fields: List[str] = None):
        if fields is None:
            fields = ["name", "id"]
        fields = ",".join(fields)
        class_name = "standard" if standard else "custom"
        url = f"{self.request_base_url_v2_beta}/questions?fields={fields}&class={class_name}"
        response = self._request("get", url, headers=self.headers)
        self._check_response(response)
        return response.json()["result"]

    def get_qualifications_dict(self):
        qualification_list = self.get_questions(standard=False) + self.get_questions(
            standard=True
        )
        return {q["name"]: q["id"] for q in qualification_list}

    def get_cost(self, survey_number):
        url = "https://api.samplicio.us/v1/reports/surveys/financesummary.json"
        data = json.dumps({"survey_ids": [survey_number]})
        headers = {
            "Content-type": "application/json",
            "Accept": "text/plain",
            **self.headers,
        }
        response = self._request("post", url, data=data, headers=headers)
        summary = response.json()["summary"]
        total_completes = summary["completes"]
        total_cost = float(summary["total_cost"])
        cost_per_complete = total_cost / total_completes if total_completes > 0 else 0
        return {
            "total": total_cost,
            "sample": summary["sample_cost"],
            "fee": summary["buyer_fees"],
            "currency": summary["currency"],
            "total_completes": total_completes,
            "cost_per_complete": cost_per_complete,
        }

    def estimate(
        self,
        language_code,
        country_code,
        completes,
        wage,
        survey_length,
        duration,
        delay=2 * 7 * 24,
        incidence_rate=0.6,
        collects_pii=False,
        qualifications=None,
        print_results=True,
    ):
        """
        Estimate the audience (if the number of participants is feasible and if the wage is reasonable) for a survey.
        :param language_code: Lucid code for the language; NOTE this is not the same as the ISO 639-1 code.
            See `psynet lucid locale` for a list of all available languages.
        :param country_code: Lucid code for the country; NOTE this is not the same as the ISO 3166-1 alpha-2 code.
            See `psynet lucid locale` for a list of all available countries.
        :param completes: Number of participants needed for the survey.
        :param wage: Wage per hour in the currency of the Lucid account
        :param survey_length: Expected length of the survey in minutes.
        :param duration: Over which time period is available on the marketplace.
        :param delay: Delay in hours, by default expecting the data collection to start in 2 weeks.
        :param incidence_rate: Expected incidence rate. Default is 0.6. Set to adequate value for your survey.
        :param collects_pii: Whether the survey collects personally identifiable information. Default is False.
        :param qualifications: Dictionary of qualifications. Default is None.
        :param print_results: Whether to print the results. Default is True.
        :return:
        """
        from dallinger.recruiters import handle_and_raise_recruitment_error

        url = f"{self.request_base_url_v2_beta}/reach/v2/audience-estimate"
        now = datetime.now()
        start_date = now + timedelta(hours=delay)
        end_date = start_date + timedelta(hours=duration)
        start_date_str = start_date.astimezone().isoformat()
        end_date_str = end_date.astimezone().isoformat()

        price = wage * survey_length / 60

        country_language_df = self.get_lucid_country_language_lookup()
        if len(country_language_df.query(f"language_tag == '{language_code}'")) == 0:
            raise ValueError(f"Language code {language_code} not found.")
        elif len(country_language_df.query(f"country_tag == '{country_code}'")) == 0:
            raise ValueError(f"Country code {country_code} not found.")
        elif (
            len(
                country_language_df.query(
                    f"language_tag == '{language_code}' and country_tag == '{country_code}'"
                )
            )
            == 0
        ):
            raise ValueError(
                f"Language {language_code} not spoken in country {country_code}."
            )
        if qualifications is None:
            qualifications = [
                {
                    "Name": "MS_is_mobile",
                    "QuestionID": 8214,
                    "LogicalOperator": "NOT",
                    "NumberOfRequiredConditions": 0,
                    "IsActive": True,
                    "Order": 1,
                    "PreCodes": ["true"],
                },
                {
                    "Name": "MS_browser_type_Non_Wurfl",
                    "QuestionID": 1035,
                    "LogicalOperator": "OR",
                    "NumberOfRequiredConditions": 0,
                    "IsActive": True,
                    "Order": 2,
                    "PreCodes": ["Chrome"],
                },
            ]

        minified_qualifications = []
        for qualification in qualifications:
            for condition in qualification["PreCodes"]:
                minified_qualifications.append(
                    {"question_id": qualification["QuestionID"], "condition": condition}
                )

        data = json.dumps(
            {
                "collects_pii": collects_pii,
                "completes": completes,
                "start_date": start_date_str,
                "end_date": end_date_str,
                "incidence_rate": incidence_rate,
                "length_of_interview": survey_length,
                "locale": f"{language_code.lower()}_{country_code.lower()}",
                "price": price,
                "targets": [
                    {"qualifications": minified_qualifications, "quota": completes}
                ],
            }
        )

        headers = {
            "Content-type": "application/json",
            "Accept": "text/plain",
            **self.headers,
        }
        response = self._request("post", url, data=data, headers=headers)

        if not response.ok:
            handle_and_raise_recruitment_error(
                LucidServiceException(
                    f"Error estimating audience. Status returned: {response.status_code}, reason: {response.reason}, response: {response.text}"
                )
            )
        result = response.json()["result"]

        if result["completes_prediction"]["min"] >= completes:
            realistic_completes = success(bold("reachable"))
        elif result["completes_prediction"]["max"] < completes:
            realistic_completes = error(bold("not reachable"))
        else:
            realistic_completes = warning(bold("difficult"))
        target = result["targets"][0]
        min_price, max_price = (
            target["price_prediction"]["min"],
            target["price_prediction"]["max"],
        )
        min_wage, max_wage = (
            min_price * 60 / survey_length,
            max_price * 60 / survey_length,
        )
        min_val, max_val = (
            target["completes_prediction"]["min"],
            target["completes_prediction"]["max"],
        )

        if wage < min_wage:
            realistic_wage = f"{error(bold('underpaying'))}"
        elif wage > max_wage:
            realistic_wage = f"{warning(bold('overpaying'))}"
        else:
            realistic_wage = f"{success(bold('Wage is ok'))}"
        if print_results:
            print(f"{bold('Completes')} ({realistic_completes})")
            print(f"    target: {bold(completes)}")
            print(f"    estimated: [{min_val}, {max_val}]")
            print(f"{bold('Price')} ({realistic_wage})")
            print(f"    target: {bold(price)} {self.currency}")
            print(f"    estimated: [{min_price:.2f}, {max_price:.2f}] {self.currency}")
            print(f"{bold('Wage per hour')} ({realistic_wage})")
            print(f"    target: {bold(wage)} {self.currency}/h")
            print(f"    estimated: [{min_wage:.1f}, {max_wage:.1f}] {self.currency}/h")
        return result


class DevLucidService(LucidService):
    """A :class:`LucidService` that simulates the Lucid API instead of calling it.

    ``dev-lucid-recruiter`` uses it, so that local runs and deployments with
    that recruiter never create, change or close a Lucid survey, and the
    server never sends respondent completions or terminations to Lucid. The
    simulated survey stays ``awarded``, like a created survey that is not yet
    live. Lucid API calls that the recruiter doesn't make raise
    :class:`LucidServiceException` instead of reaching Lucid.

    The participant's browser is still sent to Lucid's callback URL at the
    end; Lucid rejects it and shows an error page.
    """

    SURVEY_NUMBER = 123456789
    SURVEY_SID = "DEV-LUCID-SID"

    def __init__(self, recruitment_config, exp_config=None):
        super().__init__(
            api_key="dev-lucid-api-key",
            sha1_hashing_key="dev-lucid-sha1-hashing-key",
            exp_config=exp_config,
            recruitment_config=recruitment_config,
        )

    @classmethod
    def log(cls, text):
        logger.info(f"DEV LUCID RECRUITER (simulated, nothing sent to Lucid): {text}")

    def _request(self, method, url, **kwargs):
        raise LucidServiceException(
            f"dev-lucid-recruiter does not simulate {method.upper()} {url}; "
            "nothing was sent to Lucid."
        )

    def create_survey(
        self,
        publish_experiment,
        bid_length_of_interview,
        live_url,
        name,
        quota,
        quota_cpi,
    ):
        """Return a simulated survey."""
        self.log(
            f"Create survey '{name}' with quota {quota}, CPI {quota_cpi} and "
            f"entry link {live_url}."
        )
        return {
            "SurveyNumber": self.SURVEY_NUMBER,
            "SurveySID": self.SURVEY_SID,
            "ClientSurveyLiveURL": live_url,
        }

    def remove_default_qualifications_from_survey(self, survey_number):
        """Log the removal of Lucid's default qualifications."""
        self.log(f"Remove default qualifications from survey {survey_number}.")

    def add_qualifications_to_survey(self, survey_number):
        """Log the qualifications that would be added."""
        qualifications = self.recruitment_config.get("qualifications") or []
        self.log(f"Add {len(qualifications)} qualifications to survey {survey_number}.")

    def get_submissions(self, survey_number, days_lookback=90, use_cache=True):
        """Return no sessions, as nobody enters a simulated survey through Lucid."""
        _check_external_call_allowed()
        return []

    def _get_survey_fields(self, survey_number, fields):
        values = {
            "status": "awarded",
            "quantity": 0,
            "total_completes": 0,
            "total_screens": 0,
            "last_complete_date": None,
        }
        return [values[field] for field in fields]

    def _patch_survey(self, survey_number, data):
        self.log(f"Update survey {survey_number} with {data}.")
        return {}

    def send_exit_request(self, rid, ris):
        """Log the callback and return a successful response."""
        self.log(
            f"Exit request for RID '{rid}': {self.generate_submit_url(ris=ris, rid=rid)}"
        )
        response = requests.Response()
        response.status_code = 200
        return response


def get_lucid_service(config=None, recruitment_config=None):
    """
    Create a :class:`LucidService` client for the Lucid (Cint) API.

    Reads ``lucid_api_key`` and ``lucid_sha1_hashing_key`` from the experiment config
    when run in an experiment directory (one with ``config.txt``), otherwise from
    ``~/.dallingerconfig``.

    Parameters
    ----------
    config : dallinger.config.Configuration, optional
        Experiment config; loaded if omitted. Ignored outside an experiment directory.
    recruitment_config : dict, optional
        Lucid recruitment config, as returned by
        :func:`psynet.lucid.qualifications.create_lucid_recruitment_config`.

    Returns
    -------
    LucidService
    """
    if os.path.exists("config.txt"):
        if config is None:
            config = get_config()
        config_entries = config
    else:
        import configparser

        config = configparser.ConfigParser()
        dallinger_config = os.path.join(os.path.expanduser("~"), ".dallingerconfig")
        assert os.path.exists(dallinger_config), (
            f"Could not find Dallinger config file at {dallinger_config}"
        )
        config.read(dallinger_config)
        config_entries = {}
        for section in config.sections():
            for key, value in config.items(section):
                config_entries[key] = value
    if recruitment_config is None:
        recruitment_config = {}
    return LucidService(
        api_key=config_entries.get("lucid_api_key"),
        sha1_hashing_key=config_entries.get("lucid_sha1_hashing_key"),
        exp_config=config,
        recruitment_config=recruitment_config,
    )


def get_lucid_rid(rid):
    from psynet.recruiters import LucidRID

    try:
        lucid_rid = LucidRID.query.filter_by(rid=rid).one()
    except NoResultFound:
        raise NoResultFound(
            f"No LucidRID for Lucid RID '{rid}' found. This should never happen."
        )
    except MultipleResultsFound:
        raise MultipleResultsFound(
            f"Multiple rows for Lucid RID '{rid}' found. This should never happen."
        )

    return lucid_rid
