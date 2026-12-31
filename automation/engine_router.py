from __future__ import annotations

from automation.engines.common import FlowEngine
from automation.engines.traditional import TraditionalFlowEngine


class FlowEngineRouter:
    """Elige el motor de cada corrida. Hoy solo existe el tradicional.

    El motor de extension se elimino: nunca llego a usarse en produccion
    (`LocalConfigService` ya convertia "extension" en "traditional") y aun asi
    se construia en cada arranque. Cualquier modo desconocido cae aqui.
    """

    def __init__(self, traditional_engine: FlowEngine | None = None) -> None:
        self._traditional = traditional_engine or TraditionalFlowEngine()

    def resolve(self, mode: str) -> FlowEngine:
        return self._traditional
