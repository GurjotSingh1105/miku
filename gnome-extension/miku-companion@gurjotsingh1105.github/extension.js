import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import { Extension } from 'resource:///org/gnome/shell/extensions/extension.js';

const DBUS_NAME = 'org.miku.DesktopCompanion';
const DBUS_PATH = '/org/miku/DesktopCompanion';

const DBUS_IFACE = `
<node>
  <interface name="org.miku.DesktopCompanion">
    <method name="GetCursorPos">
      <arg type="i" direction="out" name="x"/>
      <arg type="i" direction="out" name="y"/>
    </method>
    <method name="GetActiveWindow">
      <arg type="i" direction="out" name="x"/>
      <arg type="i" direction="out" name="y"/>
      <arg type="i" direction="out" name="width"/>
      <arg type="i" direction="out" name="height"/>
      <arg type="b" direction="out" name="has_focus"/>
      <arg type="s" direction="out" name="title"/>
    </method>
  </interface>
</node>
`;

function _isMikuWindow(win) {
    if (!win)
        return false;

    try {
        const actor = win.get_compositor_private?.();
        if (actor?.is_destroyed?.())
            return false;

        const winType = win.get_window_type?.();
        if (
            winType !== Meta.WindowType.NORMAL &&
            winType !== Meta.WindowType.UTILITY &&
            winType !== Meta.WindowType.DIALOG
        )
            return false;

        if (win.is_override_redirect?.())
            return false;

        const wmClass = (win.get_wm_class?.() ?? '').toLowerCase();
        const wmInstance = (win.get_wm_class_instance?.() ?? '').toLowerCase();
        const title = (win.get_title?.() ?? '').toLowerCase();

        if (
            wmClass.includes('miku') ||
            wmClass.includes('linux-cat-pet') ||
            wmInstance.includes('miku') ||
            wmInstance.includes('linux-cat-pet')
        )
            return true;

        return (
            title === 'miku' ||
            title === 'linux-cat-pet' ||
            title.startsWith('miku —') ||
            title.startsWith('miku -') ||
            title.includes('linux desktop cat') ||
            title.includes('desktop cat')
        );
    } catch (_err) {
        // Meta.Window may already be finalized if it closed before the idle callback ran.
        return false;
    }
}

export default class MikuCompanionExtension extends Extension {
    enable() {
        this._dbus = null;
        this._dbusOwnerId = 0;
        this._mapSignalId = 0;
        this._windowCreatedId = 0;
        this._idleIds = new Set();

        this._dbus = Gio.DBusExportedObject.wrapJSObject(DBUS_IFACE, this);
        this._dbus.export(Gio.DBus.session, DBUS_PATH);
        this._dbusOwnerId = Gio.bus_own_name(
            Gio.BusType.SESSION,
            DBUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            null,
            null,
            null
        );

        this._mapSignalId = global.window_manager.connect('map', (_wm, actor) => {
            this._handleWindow(actor?.meta_window);
        });

        this._windowCreatedId = global.display.connect('window-created', (_display, win) => {
            this._scheduleWindowCheck(win);
        });

        for (const actor of global.get_window_actors()) {
            this._handleWindow(actor?.meta_window);
        }
    }

    disable() {
        if (this._mapSignalId) {
            global.window_manager.disconnect(this._mapSignalId);
            this._mapSignalId = 0;
        }

        if (this._windowCreatedId) {
            global.display.disconnect(this._windowCreatedId);
            this._windowCreatedId = 0;
        }

        for (const id of this._idleIds) {
            GLib.Source.remove(id);
        }
        this._idleIds.clear();

        if (this._dbus) {
            try {
                this._dbus.flush();
            } catch (_err) {
                // Ignore flush errors during extension teardown.
            }
            this._dbus.unexport();
            this._dbus = null;
        }

        if (this._dbusOwnerId) {
            Gio.bus_unown_name(this._dbusOwnerId);
            this._dbusOwnerId = 0;
        }
    }

    _scheduleWindowCheck(win) {
        if (!win)
            return;

        const id = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._idleIds.delete(id);
            this._handleWindow(win);
            return GLib.SOURCE_REMOVE;
        });
        this._idleIds.add(id);
    }

    _handleWindow(win) {
        if (!_isMikuWindow(win))
            return;

        try {
            if (!win.is_above?.())
                win.make_above?.();

            if (!win.is_on_all_workspaces?.())
                win.stick?.();
        } catch (_err) {
            // Ignore finalized windows.
        }
    }

    GetCursorPos() {
        const [x, y] = global.get_pointer();
        return [
            Number.isFinite(x) ? Math.round(x) : 0,
            Number.isFinite(y) ? Math.round(y) : 0,
        ];
    }

    GetActiveWindow() {
        try {
            const win = global.display.focus_window ?? global.display.get_focus_window?.() ?? null;
            if (!win)
                return [0, 0, 0, 0, false, ''];

            const rect = win.get_frame_rect?.();
            if (!rect)
                return [0, 0, 0, 0, false, ''];

            return [
                Number.isFinite(rect.x) ? Math.round(rect.x) : 0,
                Number.isFinite(rect.y) ? Math.round(rect.y) : 0,
                Number.isFinite(rect.width) ? Math.round(rect.width) : 0,
                Number.isFinite(rect.height) ? Math.round(rect.height) : 0,
                true,
                String(win.get_title?.() ?? ''),
            ];
        } catch (_err) {
            return [0, 0, 0, 0, false, ''];
        }
    }
}
