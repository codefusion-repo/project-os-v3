package dev.luchtar.window;

import android.accessibilityservice.AccessibilityService;
import android.view.accessibility.AccessibilityEvent;

/** No event recording. Inspect only the authorized window during a sample or assisted session. */
public final class WindowService extends AccessibilityService {
    static volatile WindowService active;

    @Override protected void onServiceConnected() { active = this; }
    @Override public void onAccessibilityEvent(AccessibilityEvent event) {}
    @Override public void onInterrupt() {}

    @Override public void onDestroy() {
        if (active == this) active = null;
        super.onDestroy();
    }
}
