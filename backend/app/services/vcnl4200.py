"""VCNL4200 control following Rickx's ThinkSmart View user-space driver."""

from pathlib import Path
import threading
import time


class Vcnl4200:
    ADDRESS = 0x51
    DEVICE_ID = 0x1058
    # Rickx's tested configuration: 200 mA pulsed IR, low duty cycle.
    PS_CONFIG = 0x00CA
    PS_LED_CONFIG = 0x0700
    # Vishay datasheet: 50 ms integration, 0.024 lx/count, reserved upper byte 0x01.
    ALS_CONFIG = 0x0100

    def __init__(self, iio_root: Path = Path("/sys/bus/iio/devices")) -> None:
        self._iio_root = iio_root
        self._iio: Path | None = None
        self._bus_number: int | None = None
        self._ps_enabled: bool | None = None
        self._als_enabled: bool | None = None
        self._lock = threading.Lock()
        self.backend = "unavailable"

    def _find_iio(self) -> Path | None:
        for device in self._iio_root.glob("iio:device*"):
            try:
                name = (device / "name").read_text().strip().lower()
                if "vcnl4200" in name and (device / "in_proximity_raw").exists():
                    return device
            except OSError:
                continue
        return None

    def _find_bus(self) -> int:
        from smbus2 import SMBus

        # Rickx's image exposes i2c-0. Older board configurations may use i2c-3.
        for number in (0, 3):
            try:
                with SMBus(number) as bus:
                    if bus.read_word_data(self.ADDRESS, 0x0E) == self.DEVICE_ID:
                        return number
            except OSError:
                continue
        raise OSError("VCNL4200 (0x1058) not found on i2c-0 or i2c-3")

    def read(self, proximity: bool, ambient: bool) -> tuple[int | None, int | None]:
        with self._lock:
            return self._read(proximity, ambient)

    def _read(self, proximity: bool, ambient: bool) -> tuple[int | None, int | None]:
        # Respect an existing kernel driver, never access a claimed I2C address directly.
        self._iio = self._find_iio()
        if self._iio:
            self.backend = f"iio:{self._iio.name}"
            prox = int((self._iio / "in_proximity_raw").read_text()) if proximity else None
            lux = None
            if ambient:
                processed = self._iio / "in_illuminance_input"
                raw = self._iio / "in_illuminance_raw"
                scale = self._iio / "in_illuminance_scale"
                if processed.exists():
                    lux = round(float(processed.read_text()))
                elif raw.exists() and scale.exists():
                    lux = round(float(raw.read_text()) * float(scale.read_text()))
            return prox, lux

        if self._bus_number is not None and not proximity and not ambient and self._ps_enabled is False and self._als_enabled is False:
            return None, None
        try:
            from smbus2 import SMBus
            if self._bus_number is None:
                self._bus_number = self._find_bus()
            with SMBus(self._bus_number) as bus:
                ps_just_enabled = proximity and not self._ps_enabled
                if self._ps_enabled != proximity:
                    if proximity:
                        bus.write_word_data(self.ADDRESS, 0x04, self.PS_LED_CONFIG)
                    bus.write_word_data(self.ADDRESS, 0x03, self.PS_CONFIG | (0 if proximity else 1))
                    self._ps_enabled = proximity
                if self._als_enabled != ambient:
                    bus.write_word_data(self.ADDRESS, 0x00, self.ALS_CONFIG | (0 if ambient else 1))
                    self._als_enabled = ambient
                    if ambient:
                        time.sleep(0.06)
                prox = bus.read_word_data(self.ADDRESS, 0x08) if proximity and not ps_just_enabled else None
                lux = round(bus.read_word_data(self.ADDRESS, 0x09) * 0.024) if ambient else None
            self.backend = f"smbus2:i2c-{self._bus_number}"
            return prox, lux
        except (ImportError, OSError):
            self.backend = "unavailable"
            self._bus_number = None
            self._ps_enabled = self._als_enabled = None
            raise

    def shutdown(self) -> None:
        if self._bus_number is not None:
            self.read(False, False)
