from ..media import recode_wav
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


class AudioRecordTrial(RecordTrial):
    """
    Mixin for trials that record audio and analyze the recording on the server.

    List it before the trial class, for example
    ``class SingingTrial(AudioRecordTrial, StaticTrial)``, and implement
    ``analyze_recording``.
    """

    def sanitize_recording(self, path):
        recode_wav(path)


class AudioImitationChain(MediaImitationChain):
    """
    The class of audio imitation chains.
    """

    polymorphic_identity = "psynet.trial.audio.AudioImitationChainNetwork"

    pass


class AudioImitationChainTrial(AudioRecordTrial, MediaImitationChainTrial):
    """
    A Trial class for audio imitation chains.
    The user must override
    :meth:`~psynet.trial.record.RecordTrial.analyze_recording` and
    :meth:`~psynet.trial.main.Trial.show_trial`.
    """

    pass


class AudioImitationChainNode(MediaImitationChainNode):
    """
    A Node class for audio imitation chains.
    """

    pass


class AudioImitationChainTrialMaker(MediaImitationChainTrialMaker):
    """
    A TrialMaker class for audio imitation chains;
    see the documentation for
    :class:`~psynet.trial.chain.ChainTrialMaker`
    for usage instructions.
    """

    @property
    def default_chain_class(self):
        return AudioImitationChain


__getattr__ = renamed_classes(
    __name__,
    {
        "AudioImitationChainNetwork": "AudioImitationChain",
        "MediaImitationChainNetwork": "MediaImitationChain",
    },
)
