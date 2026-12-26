"""Job-bound, external Android QA for a verified Expo APK."""
import time

from .visual import serve_visual


class ExpoSession:
    """Use only a driver already bound to the authorized Job and installation."""

    def __init__(self, driver, receipt, active):
        if (receipt.get("stage"), receipt.get("platform"), receipt.get("kind")) != ("qa", "android", "apk"):
            raise ValueError("EXPO_QA_REQUIRED")
        self.driver = driver
        self._session = driver.session_id
        self._package = receipt["package"]
        self._authorized = active
        self._closed = False
        self._guard()

    def active(self):
        if self._closed:
            return False
        try:
            if (self._session and self._authorized() and self.driver.session_id == self._session
                    and self.driver.current_package == self._package):
                return True
        except Exception:
            # A disconnected controller cannot safely reuse a pending action.
            pass
        self._closed = True
        return False

    def _guard(self):
        if not self.active():
            raise RuntimeError("EXPO_SESSION_LOST")

    def wait(self, selector, timeout=5):
        strategy, label = selector
        if strategy not in ("id", "accessibility id") or not label or not 0 < timeout <= 30:
            raise ValueError("EXPO_INVALID_SELECTOR")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            matches = self._observe(lambda: self.driver.find_elements(strategy, label))
            if len(matches) > 1:
                raise ValueError("EXPO_AMBIGUOUS")
            if matches and self._observe(matches[0].is_displayed) and time.monotonic() < deadline:
                return matches[0]
            time.sleep(.05)
        raise TimeoutError("EXPO_NOT_VISIBLE")

    def _observe(self, operation):
        return self._checked(operation, "EXPO_OBSERVATION_LOST")

    def _apply(self, operation):
        self._checked(operation, "EXPO_UNCONFIRMED")

    def _checked(self, operation, failure):
        self._guard()
        try:
            result = operation()
        except Exception:
            self._closed = True
            raise RuntimeError(failure) from None
        self._guard()
        return result

    def tap(self, selector):
        self._apply(self.wait(selector).click)

    def write(self, selector, text):
        field = self.wait(selector)
        self._apply(field.clear)
        self._apply(lambda: field.send_keys(text))

    def serve(self, capture_app, gesture):
        """Both callbacks must be restricted to this app by the target provider."""
        try:
            serve_visual(capture_app, lambda event: self._apply(lambda: gesture(event)), self.active)
        finally:
            self._closed = True
