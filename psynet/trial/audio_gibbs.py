from ..renames import renamed_classes
from .media_gibbs import (  # noqa
    AudioGibbsChain,
    AudioGibbsNode,
    AudioGibbsTrial,
    AudioGibbsTrialMaker,
)

__getattr__ = renamed_classes(__name__, {"AudioGibbsNetwork": "AudioGibbsChain"})
