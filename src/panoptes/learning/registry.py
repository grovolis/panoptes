from panoptes.learning.calibration import CALIBRATION
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.producers import Producer
from panoptes.learning.rhythms import RHYTHMS

PRODUCERS: tuple[Producer, ...] = (FORGETTING, CALIBRATION, RHYTHMS)
