from ..renames import renamed_classes
from ..utils import get_logger
from .record import (
    MediaImitationChain,
    MediaImitationChainNode,
    MediaImitationChainTrial,
    MediaImitationChainTrialMaker,
    RecordTrial,
)

logger = get_logger()


class CameraRecordTrial(RecordTrial):
    """
    Mixin for camera-recording trials that analyze the recording on the server.

    List it before the trial class and implement ``analyze_recording``.
    """

    pass


class ScreenRecordTrial(RecordTrial):
    pass


class CameraImitationChain(MediaImitationChain):
    """
    The class of camera imitation chains.
    """

    polymorphic_identity = "psynet.trial.video.CameraImitationChainNetwork"

    media_extension = ".webm"


class CameraImitationChainTrial(CameraRecordTrial, MediaImitationChainTrial):
    """
    A Trial class for camera imitation chains.
    The user must override
    :meth:`~psynet.trial.record.RecordTrial.analyze_recording` and
    :meth:`~psynet.trial.main.Trial.show_trial`.
    """

    pass


class CameraImitationChainNode(MediaImitationChainNode):
    """
    A Node class for camera imitation chains.
    Users must override the
    :meth:`~psynet.trial.record.MediaImitationChainNode.synthesize_target` method.
    """

    media_extension = ".webm"


class CameraImitationChainTrialMaker(MediaImitationChainTrialMaker):
    """
    A TrialMaker class for camera imitation chains;
    see the documentation for
    :class:`~psynet.trial.chain.ChainTrialMaker`
    for usage instructions.
    """

    @property
    def default_chain_class(self):
        return CameraImitationChain


__getattr__ = renamed_classes(
    __name__,
    {
        "CameraImitationChainNetwork": "CameraImitationChain",
        "MediaImitationChainNetwork": "MediaImitationChain",
    },
)
