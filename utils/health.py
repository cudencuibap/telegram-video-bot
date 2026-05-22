from dataclasses import dataclass


@dataclass
class HealthState:
    ready: bool = False
