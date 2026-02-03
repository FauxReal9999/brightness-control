#!/usr/bin/env python3
"""
Brightness Control App
Menu bar app for macOS that adjusts monitor brightness on a schedule.
Uses m1ddc for Apple Silicon external monitor control.
"""

import rumps
import subprocess
import os
import sys
import fcntl
from datetime import datetime
from pathlib import Path

# App paths
APP_DIR = Path(__file__).parent
SCHEDULE_FILE = APP_DIR / "schedule.txt"
LOCK_FILE = APP_DIR / ".brightness_app.lock"

# Brightness levels for gauge icons
GAUGE_ICONS = {
    0: "○",      # 0-10%
    10: "◔",     # 10-25%
    25: "◑",     # 25-50%
    50: "◕",     # 50-75%
    75: "●",     # 75-100%
}


def get_gauge_icon(brightness):
    """Return appropriate icon for brightness level."""
    for threshold in sorted(GAUGE_ICONS.keys(), reverse=True):
        if brightness >= threshold:
            return GAUGE_ICONS[threshold]
    return GAUGE_ICONS[0]


def ensure_single_instance():
    """Ensure only one instance of the app runs."""
    global lock_file_handle
    try:
        lock_file_handle = open(LOCK_FILE, 'w')
        fcntl.flock(lock_file_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (IOError, OSError):
        return False


def get_displays():
    """Get list of external displays."""
    try:
        result = subprocess.run(['/opt/homebrew/bin/m1ddc', 'display', 'list'], 
                                capture_output=True, text=True, timeout=5)
        displays = []
        for line in result.stdout.strip().split('\n'):
            if line.strip():
                # Parse "[1] Monitor Name (UUID)"
                if line.startswith('['):
                    idx = line.split(']')[0].strip('[')
                    displays.append(idx)
        return displays if displays else ['1']
    except Exception as e:
        print(f"Error listing displays: {e}")
        return ['1']


def get_current_brightness(display='1'):
    """Get current display brightness (0-100)."""
    try:
        result = subprocess.run(['/opt/homebrew/bin/m1ddc', 'get', 'luminance', '-d', display], 
                                capture_output=True, text=True, timeout=5)
        val = int(result.stdout.strip())
        # m1ddc returns 0-100 normally, but sometimes negative on read errors
        if val < 0:
            return None  # Read failed, use cached value
        return val
    except Exception as e:
        print(f"Error getting brightness: {e}")
        return None


def set_brightness(level, display='1'):
    """Set display brightness (0-100)."""
    level = max(0, min(100, level))
    try:
        subprocess.run(['/opt/homebrew/bin/m1ddc', 'set', 'luminance', str(level), '-d', display], 
                       check=True, timeout=5)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Error setting brightness: {e}")
        return False
    except subprocess.TimeoutExpired:
        print("Timeout setting brightness")
        return False


class BrightnessApp(rumps.App):
    def __init__(self):
        super(BrightnessApp, self).__init__("●", quit_button=None)
        
        self.schedule = []
        self.schedule_mtime = 0
        self.override_enabled = False
        self.current_brightness = 50  # Default, will update
        self.displays = get_displays()
        
        # Try to get actual brightness
        actual = get_current_brightness()
        if actual is not None:
            self.current_brightness = actual
        
        # Build menu
        self.override_item = rumps.MenuItem("Override Schedule", callback=self.toggle_override)
        self.brightness_display = rumps.MenuItem(f"Brightness: {self.current_brightness}%")
        self.brightness_display.set_callback(None)
        
        self.menu = [
            self.brightness_display,
            None,
            ("Set Brightness", [
                rumps.MenuItem("100%", callback=lambda _: self.set_manual(100)),
                rumps.MenuItem("80%", callback=lambda _: self.set_manual(80)),
                rumps.MenuItem("60%", callback=lambda _: self.set_manual(60)),
                rumps.MenuItem("40%", callback=lambda _: self.set_manual(40)),
                rumps.MenuItem("20%", callback=lambda _: self.set_manual(20)),
                rumps.MenuItem("10%", callback=lambda _: self.set_manual(10)),
                None,
                rumps.MenuItem("Custom...", callback=self.custom_brightness),
            ]),
            None,
            self.override_item,
            None,
            rumps.MenuItem("Reload Schedule", callback=self.reload_schedule),
            rumps.MenuItem("Edit Schedule", callback=self.edit_schedule),
            None,
            rumps.MenuItem("Quit", callback=rumps.quit_application),
        ]
        
        self.load_schedule()
        self.update_icon()
        
        # Timer: check every 60 seconds
        self.timer = rumps.Timer(self.check_schedule, 60)
        self.timer.start()
        
        # Initial check
        self.check_schedule(None)
    
    def load_schedule(self):
        """Load schedule from file."""
        self.schedule = []
        
        if not SCHEDULE_FILE.exists():
            self.create_default_schedule()
        
        try:
            mtime = SCHEDULE_FILE.stat().st_mtime
            if mtime != self.schedule_mtime:
                self.schedule_mtime = mtime
                
                with open(SCHEDULE_FILE, 'r') as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith('#'):
                            continue
                        parts = line.split()
                        if len(parts) >= 2:
                            try:
                                time_str = parts[0]
                                brightness = int(parts[1])
                                hour = int(time_str[:2])
                                minute = int(time_str[2:]) if len(time_str) > 2 else 0
                                self.schedule.append((hour, minute, brightness))
                            except (ValueError, IndexError):
                                continue
                
                self.schedule.sort(key=lambda x: (x[0], x[1]))
                print(f"Loaded schedule: {self.schedule}")
        except Exception as e:
            print(f"Error loading schedule: {e}")
    
    def create_default_schedule(self):
        """Create a default schedule file."""
        default = """# Brightness Schedule
# Format: HHMM brightness_level (0-100)
# Lines starting with # are comments

0600 100
1800 80
2000 60
2100 40
2200 20
"""
        with open(SCHEDULE_FILE, 'w') as f:
            f.write(default)
    
    def get_scheduled_brightness(self):
        """Get brightness for current time based on schedule."""
        if not self.schedule:
            return None
        
        now = datetime.now()
        current_minutes = now.hour * 60 + now.minute
        
        scheduled_brightness = None
        for hour, minute, brightness in self.schedule:
            entry_minutes = hour * 60 + minute
            if entry_minutes <= current_minutes:
                scheduled_brightness = brightness
        
        # Before first entry = use last entry (wraps around)
        if scheduled_brightness is None and self.schedule:
            scheduled_brightness = self.schedule[-1][2]
        
        return scheduled_brightness
    
    def check_schedule(self, _):
        """Check and apply scheduled brightness."""
        # Reload if file changed
        if SCHEDULE_FILE.exists():
            try:
                mtime = SCHEDULE_FILE.stat().st_mtime
                if mtime != self.schedule_mtime:
                    self.load_schedule()
            except:
                pass
        
        if self.override_enabled:
            return
        
        scheduled = self.get_scheduled_brightness()
        if scheduled is not None and scheduled != self.current_brightness:
            self.apply_brightness(scheduled)
    
    def apply_brightness(self, level):
        """Apply brightness to all displays and update UI."""
        success = False
        for display in self.displays:
            if set_brightness(level, display):
                success = True
        
        if success:
            self.current_brightness = level
            self.update_icon()
            self.brightness_display.title = f"Brightness: {level}%"
    
    def update_icon(self):
        """Update menu bar icon."""
        self.title = get_gauge_icon(self.current_brightness)
    
    def toggle_override(self, sender):
        """Toggle schedule override."""
        self.override_enabled = not self.override_enabled
        sender.state = self.override_enabled
        
        if not self.override_enabled:
            self.check_schedule(None)
    
    def set_manual(self, level):
        """Set manual brightness."""
        self.override_enabled = True
        self.override_item.state = True
        self.apply_brightness(level)
    
    def custom_brightness(self, _):
        """Dialog for custom brightness."""
        response = rumps.Window(
            message="Enter brightness level (0-100):",
            title="Custom Brightness",
            default_text=str(self.current_brightness),
            ok="Set",
            cancel="Cancel"
        ).run()
        
        if response.clicked:
            try:
                level = int(response.text)
                if 0 <= level <= 100:
                    self.set_manual(level)
                else:
                    rumps.alert("Invalid input", "Please enter a number between 0 and 100")
            except ValueError:
                rumps.alert("Invalid input", "Please enter a number between 0 and 100")
    
    def reload_schedule(self, _):
        """Force reload schedule."""
        self.schedule_mtime = 0
        self.load_schedule()
        self.check_schedule(None)
        rumps.notification("Brightness Control", "Schedule Reloaded", 
                          f"Loaded {len(self.schedule)} entries")
    
    def edit_schedule(self, _):
        """Open schedule in editor."""
        if not SCHEDULE_FILE.exists():
            self.create_default_schedule()
        subprocess.run(['open', str(SCHEDULE_FILE)])


def main():
    if not ensure_single_instance():
        rumps.alert("Already Running", "Brightness Control is already running.")
        sys.exit(1)
    
    BrightnessApp().run()


if __name__ == "__main__":
    main()
