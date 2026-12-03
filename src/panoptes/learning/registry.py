from panoptes.crypto import SecretBox
from panoptes.learning.calibration import CALIBRATION
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.producers import Producer
from panoptes.learning.rhythms import RHYTHMS


def producers(box: SecretBox) -> tuple[Producer, ...]:
    """The producers a night runs, in order. The box is for those that call a model."""
    return (FORGETTING, CALIBRATION, RHYTHMS)
