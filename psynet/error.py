from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from psynet.data import SQLBase, SQLMixin, register_table
from psynet.renames import RenamedAttribute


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

    chain_id = Column(Integer, ForeignKey("network.id"), index=True)
    chain = relationship("BaseChain", back_populates="errors")
    network = RenamedAttribute("chain")
    network_id = RenamedAttribute("chain_id")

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

        This includes the IDs of the participant, chain, node, response, trial, asset, and async job.
        """
        return {k: v for k, v in self.__dict__.items() if "_id" in k}
