from panoptes.learning.calibration import CALIBRATION
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.producers import Producer

PRODUCERS: tuple[Producer, ...] = (FORGETTING, CALIBRATION)
