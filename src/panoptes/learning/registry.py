from panoptes.crypto import SecretBox
from panoptes.learning.calibration import CALIBRATION
from panoptes.learning.decisions import Decisions
from panoptes.learning.dependencies import DEPENDENCIES
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.ignorable import IGNORABLE
from panoptes.learning.producers import Producer
from panoptes.learning.reflection import Reflection
from panoptes.learning.rhythms import RHYTHMS
from panoptes.learning.routines import ROUTINES
from panoptes.learning.stale_facts import StaleFacts
from panoptes.learning.upgrades import Upgrades
from panoptes.learning.watching import WATCHING


def producers(box: SecretBox) -> tuple[Producer, ...]:
    """The producers a night runs, in order. The box is for those that call a model."""
    return (
        FORGETTING,
        CALIBRATION,
        RHYTHMS,
        ROUTINES,
        DEPENDENCIES,
        IGNORABLE,
        WATCHING,
        StaleFacts(box),
        Decisions(box),
        Upgrades(box),
        Reflection(box),
    )
