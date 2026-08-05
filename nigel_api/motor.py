"""Motor control schemas and helpers."""
from pydantic import BaseModel
from enum import Enum


class MotorNumber(int, Enum):
    MOTOR1 = 1  # Body (head rotation)
    MOTOR2 = 2  # Beak + blink


class MotorDirection(str, Enum):
    FORWARD = "forward"
    BACKWARD = "backward"
    STOP = "stop"


class MotorCommand(BaseModel):
    motor: MotorNumber
    direction: MotorDirection
    speed: int = 0  # PWM 0-255

    def to_esp32_cmd(self) -> str:
        return f"motor{self.motor.value}:{self.direction.value}:{self.speed}"