import threading
from contextlib import contextmanager

from dallinger import db
from sqlalchemy import Column, ForeignKey, Integer, String, func
from sqlalchemy.orm import Session, relationship

from psynet.data import SQLBase, SQLMixin, register_table
from psynet.db import transaction
from psynet.utils import get_logger

logger = get_logger()


@register_table
class ErrorRecord(SQLBase, SQLMixin):
    __tablename__ = "error"

    # Remove default SQL columns
    failed = None
    failed_reason = None
    time_of_death = None

    token = Column(String, index=True)
    kind = Column(String)
    message = Column(String)
    traceback = Column(String)

    participant_id = Column(Integer, ForeignKey("participant.id"), index=True)
    participant = relationship(
        "psynet.participant.Participant", back_populates="errors"
    )

    network_id = Column(Integer, ForeignKey("network.id"), index=True)
    network = relationship("TrialNetwork", back_populates="errors")

    node_id = Column(Integer, ForeignKey("node.id"), index=True)
    node = relationship("TrialNode", back_populates="errors")

    response_id = Column(Integer, ForeignKey("response.id"), index=True)
    response = relationship("psynet.timeline.Response", back_populates="errors")

    trial_id = Column(Integer, ForeignKey("trial.id"), index=True)
    trial = relationship("psynet.trial.main.Trial", back_populates="errors")

    asset_id = Column(Integer, ForeignKey("asset.id"), index=True)
    asset = relationship("Asset", back_populates="errors")

    async_job_id = Column(Integer, ForeignKey("async_job.id"), index=True)
    async_job = relationship("AsyncJob", back_populates="errors")

    log_line_number = Column(Integer, nullable=True)

    def __init__(self, error, **kwargs):
        super().__init__(message=str(error), kind=type(error).__name__, **kwargs)

    @property
    def ids(self):
        """
        Returns a dictionary of IDs for the error record.

        This includes the IDs of the participant, network, node, response, trial, asset, and async job.
        """
        return {k: v for k, v in self.__dict__.items() if "_id" in k}


class ExperimentRecordedErrors(AssertionError):
    """The experiment recorded errors while a bot test was running."""


#: Set while :func:`fail_on_recorded_errors` is active once the experiment
#: records an error, so that bots stop waiting for pages that may never come.
recorded_error_seen = threading.Event()

#: How often :func:`fail_on_recorded_errors` looks for new error records.
_RECORDED_ERROR_POLL_SECONDS = 2


def _error_records_since(start, session):
    # Group divergences fail tests through fail_on_group_divergence.
    return (
        session.query(ErrorRecord)
        .filter(
            ErrorRecord.id > start,
            ErrorRecord.kind.is_distinct_from("GroupDivergenceError"),
        )
        .order_by(ErrorRecord.id)
        .all()
    )


@contextmanager
def fail_on_recorded_errors(allow_errors=False):
    """Fail a bot test if the experiment records an error while it runs.

    Errors recorded in any process count, such as one in the growth poller or
    in an async job, which the bots would otherwise only notice by waiting
    until they time out. A background thread looks for new records every few
    seconds and sets :data:`recorded_error_seen`, which stops the bots, and
    the block then raises :class:`ExperimentRecordedErrors` with the errors'
    messages and the first traceback, even if the block raised. Group
    divergences are left to :func:`~psynet.sync.fail_on_group_divergence`.
    Records from before the block, such as an earlier run against the same
    server, are ignored.

    Parameters
    ----------
    allow_errors :
        If ``True``, do nothing, for experiments that record errors on
        purpose; see
        :attr:`~psynet.experiment.Experiment.test_allow_recorded_errors`.
    """
    if allow_errors:
        yield
        return
    with transaction():
        start = db.session.query(func.max(ErrorRecord.id)).scalar() or 0
    stop = threading.Event()

    def watch():
        while not stop.wait(_RECORDED_ERROR_POLL_SECONDS):
            try:
                with Session(bind=db.engine) as session:
                    if _error_records_since(start, session):
                        recorded_error_seen.set()
                        return
            except Exception:
                logger.warning("Couldn't look for recorded errors.", exc_info=True)

    recorded_error_seen.clear()
    watcher = threading.Thread(target=watch, name="psynet-recorded-errors", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        stop.set()
        watcher.join()
        recorded_error_seen.clear()
        with transaction():
            records = [
                (record.kind, record.message, record.traceback)
                for record in _error_records_since(start, db.session)
            ]
        if records:
            lines = [f"- {kind}: {message}" for kind, message, _ in records]
            raise ExperimentRecordedErrors(
                f"The experiment recorded {len(records)} error(s) during the test:\n"
                + "\n".join(lines)
                + f"\n\nFirst traceback:\n{records[0][2]}"
            )
