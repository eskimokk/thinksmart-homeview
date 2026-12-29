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
        self._iio_probed = False
        self._bus_number: int | None = None
        self._bus: object | None = None
        self._ps_enabled: bool | None = None
        self._als_enabled: bool | None = None
        self._lock = threading.Lock()
        self.backend = "unavailable"

    def _close_bus(self) -> None:
        if self._bus is not None:
            try:
                self._bus.close()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._bus = None

    def _find_iio(self) -> Path | None:
        if self._iio_probed and (self._iio is None or self._iio.exists()):
            return self._iio
        self._iio_probed = True
        for device in self._iio_root.glob("iio:device*"):
            try:
                name = (device / "name").read_text().strip().lower()
                if "vcnl4200" in name and (device / "in_proximity_raw").exists():
                    self._iio = device
                    return device
            except OSError:
                continue
        self._iio = None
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
        # Fast no-op when both channels are already disabled (avoids 2 Hz sysfs/I2C wakeups).
        if not proximity and not ambient and self._ps_enabled is False and self._als_enabled is False:
            return None, None

        # Respect an existing kernel driver, never access a claimed I2C address directly.
        iio = self._find_iio()
        if iio:
            self.backend = f"iio:{iio.name}"
            prox = int((iio / "in_proximity_raw").read_text()) if proximity else None
            lux = None
            if ambient:
                processed = iio / "in_illuminance_input"
                raw = iio / "in_illuminance_raw"
                scale = iio / "in_illuminance_scale"
                if processed.exists():
                    lux = round(float(processed.read_text()))
                elif raw.exists() and scale.exists():
                    lux = round(float(raw.read_text()) * float(scale.read_text()))
            return prox, lux

        try:
            from smbus2 import SMBus
            if self._bus_number is None:
                self._bus_number = self._find_bus()
            if self._bus is None:
                self._bus = SMBus(self._bus_number)
            bus = self._bus
            ps_just_enabled = proximity and not self._ps_enabled
            if self._ps_enabled != proximity:
                if proximity:
                    bus.write_word_data(self.ADDRESS, 0x04, self.PS_LED_CONFIG)  # type: ignore[attr-defined]
                bus.write_word_data(self.ADDRESS, 0x03, self.PS_CONFIG | (0 if proximity else 1))  # type: ignore[attr-defined]
                self._ps_enabled = proximity
            if self._als_enabled != ambient:
                bus.write_word_data(self.ADDRESS, 0x00, self.ALS_CONFIG | (0 if ambient else 1))  # type: ignore[attr-defined]
                self._als_enabled = ambient
                if ambient:
                    time.sleep(0.06)
            prox = bus.read_word_data(self.ADDRESS, 0x08) if proximity and not ps_just_enabled else None  # type: ignore[attr-defined]
            lux = round(bus.read_word_data(self.ADDRESS, 0x09) * 0.024) if ambient else None  # type: ignore[attr-defined]
            self.backend = f"smbus2:i2c-{self._bus_number}"
            return prox, lux
        except (ImportError, OSError):
            self._close_bus()
            self.backend = "unavailable"
            self._bus_number = None
            self._ps_enabled = self._als_enabled = None
            raise

    def shutdown(self) -> None:
        with self._lock:
            try:
                if self._bus_number is not None and not self._iio:
                    self._read(False, False)
            finally:
                self._close_bus()
