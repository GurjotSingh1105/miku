"""Deterministic unit and mocked integration tests for Windows 10/11 support."""

from __future__ import annotations

import ast
from contextlib import contextmanager
import ctypes
import importlib
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
import zipfile

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import cat_pet.config as config_mod
import cat_pet.platform_linux as platform_linux
import cat_pet.platform_win as platform_win
from cat_pet.brain import MonitorRect, ScreenBounds
from cat_pet.sound import SoundEngine


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _win_session() -> platform_linux.SessionInfo:
    return platform_linux.SessionInfo(
        os_name="windows",
        session_type="",
        desktop="",
        compositor="unknown",
    )


def _make_fake_wintypes() -> Any:
    """Cross-platform ctypes Structs/Types so Win32 mocks run on Linux & Windows alike."""

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
            ("time", ctypes.c_uint32),
            ("pt_x", ctypes.c_long),
            ("pt_y", ctypes.c_long),
        ]

    return types.SimpleNamespace(
        DWORD=ctypes.c_uint32,
        RECT=_RECT,
        MSG=_MSG,
    )


@contextmanager
def _scoped_qt_modules(qt_mods: Dict[str, types.ModuleType]) -> Iterator[None]:
    saved: Dict[str, Optional[types.ModuleType]] = {}
    keys = (
        list(qt_mods.keys())
        + [
            "PyQt6",
            "PyQt6.QtCore",
            "PyQt6.QtGui",
            "PyQt6.QtWidgets",
            "cat_pet.ui_settings_qt",
            "cat_pet.backend_qt",
        ]
    )
    for name in keys:
        saved[name] = sys.modules.get(name)
        if name in qt_mods:
            sys.modules[name] = qt_mods[name]
        else:
            sys.modules.pop(name, None)
    try:
        yield
    finally:
        for name in keys:
            sys.modules.pop(name, None)
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod


def _build_minimal_pyside6() -> Dict[str, types.ModuleType]:
    """Minimal pure-Python PySide6 stub supporting ui_settings_qt and backend_qt."""

    class _BoundSignal:
        def __init__(self) -> None:
            self._cbs: List[Callable[..., Any]] = []

        def connect(self, fn: Callable[..., Any], *_args: Any) -> None:
            self._cbs.append(fn)

        def emit(self, *args: Any) -> None:
            for cb in list(self._cbs):
                cb(*args)

    class _SignalDesc:
        def __init__(self, *_types: Any) -> None:
            self._attr = f"_sig_{id(self)}"

        def __get__(self, inst: Any, _owner: Any = None) -> Any:
            if inst is None:
                return self
            sig = inst.__dict__.get(self._attr)
            if sig is None:
                sig = _BoundSignal()
                inst.__dict__[self._attr] = sig
            return sig

    def _slot(*_args: Any) -> Callable[[Any], Any]:
        return lambda fn: fn

    class _EnumGroup:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

        def __getattr__(self, _name: str) -> int:
            return 1

    class _NS:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

        def __getattr__(self, _name: str) -> Any:
            return _EnumGroup()

    class _QPoint:
        def __init__(self, x: int = 0, y: int = 0) -> None:
            self._x = int(x)
            self._y = int(y)

        def x(self) -> int:
            return self._x

        def y(self) -> int:
            return self._y

    class _QPointF:
        def __init__(self, x: float = 0.0, y: float = 0.0) -> None:
            self._x = float(x)
            self._y = float(y)

        def x(self) -> float:
            return self._x

        def y(self) -> float:
            return self._y

        def toPoint(self) -> _QPoint:
            return _QPoint(int(round(self._x)), int(round(self._y)))

    class _QRect:
        def __init__(self, x: int = 0, y: int = 0, w: int = 0, h: int = 0) -> None:
            self._x, self._y, self._w, self._h = int(x), int(y), int(w), int(h)

        def x(self) -> int:
            return self._x

        def y(self) -> int:
            return self._y

        def width(self) -> int:
            return self._w

        def height(self) -> int:
            return self._h

        def topLeft(self) -> _QPoint:
            return _QPoint(self._x, self._y)

        def center(self) -> _QPoint:
            return _QPoint(self._x + self._w // 2, self._y + self._h // 2)

        def right(self) -> int:
            return self._x + self._w - 1

        def bottom(self) -> int:
            return self._y + self._h - 1

    class _QRectF:
        def __init__(self, *_args: Any) -> None:
            pass

    class _QTimer:
        def __init__(self, _parent: Any = None) -> None:
            self.timeout = _BoundSignal()
            self._ms = 0
            self._active = False

        def setInterval(self, ms: int) -> None:
            self._ms = int(ms)

        def interval(self) -> int:
            return self._ms

        def start(self, ms: Optional[int] = None) -> None:
            if ms is not None:
                self._ms = int(ms)
            self._active = True

        def stop(self) -> None:
            self._active = False

        def isActive(self) -> bool:
            return self._active

        @staticmethod
        def singleShot(_ms: int, fn: Callable[[], Any]) -> None:
            fn()

    class _Screen:
        def __init__(self, g: _QRect, a: _QRect) -> None:
            self._g, self._a = g, a

        def geometry(self) -> _QRect:
            return self._g

        def availableGeometry(self) -> _QRect:
            return self._a

        def devicePixelRatio(self) -> float:
            return 1.0

    class _QWidget:
        def __init__(self, parent: Any = None, *_flags: Any) -> None:
            self._parent = parent
            self._visible = True
            self._enabled = True
            self._rect = _QRect(0, 0, 200, 200)
            self._title = ""
            self._obj_name = ""
            self._stylesheet = ""
            self._pos = _QPoint(0, 0)
            self._win_id = 54321
            self.destroyed = _BoundSignal()

        def setAttribute(self, *_a: Any) -> None:
            pass

        def setWindowFlags(self, *_a: Any) -> None:
            pass

        def setWindowFlag(self, *_a: Any) -> None:
            pass

        def setMouseTracking(self, *_a: Any) -> None:
            pass

        def setFixedSize(self, w: int, h: int) -> None:
            self._rect = _QRect(self._rect.x(), self._rect.y(), w, h)

        def setFixedWidth(self, w: int) -> None:
            self._rect = _QRect(self._rect.x(), self._rect.y(), w, self._rect.height())

        def setFixedHeight(self, h: int) -> None:
            self._rect = _QRect(self._rect.x(), self._rect.y(), self._rect.width(), h)

        def setFocusPolicy(self, *_a: Any) -> None:
            pass

        def setMinimumSize(self, *_a: Any) -> None:
            pass

        def setMinimumWidth(self, *_a: Any) -> None:
            pass

        def resize(self, w: int, h: int) -> None:
            self._rect = _QRect(self._rect.x(), self._rect.y(), w, h)

        def move(self, x: Any, y: Any = None) -> None:
            if isinstance(x, _QPoint):
                self._pos = x
            else:
                self._pos = _QPoint(int(x), int(y or 0))
            self._rect = _QRect(self._pos.x(), self._pos.y(), self._rect.width(), self._rect.height())

        def pos(self) -> _QPoint:
            return self._pos

        def rect(self) -> _QRect:
            return self._rect

        def width(self) -> int:
            return self._rect.width()

        def height(self) -> int:
            return self._rect.height()

        def winId(self) -> int:
            return self._win_id

        def setWindowTitle(self, t: str) -> None:
            self._title = t

        def setWindowIcon(self, *_a: Any) -> None:
            pass

        def windowIcon(self) -> "_QIcon":
            return _QIcon()

        def setPalette(self, *_a: Any) -> None:
            pass

        def setMaximumWidth(self, *_a: Any) -> None:
            pass

        def setMaximumHeight(self, *_a: Any) -> None:
            pass

        def setMinimumHeight(self, *_a: Any) -> None:
            pass

        def setContentsMargins(self, *_a: Any) -> None:
            pass

        def setSizePolicy(self, *_a: Any) -> None:
            pass

        def blockSignals(self, *_a: Any) -> bool:
            return False

        def setObjectName(self, n: str) -> None:
            self._obj_name = n

        def setProperty(self, *_a: Any) -> None:
            pass

        def setStyleSheet(self, s: str) -> None:
            self._stylesheet = s

        def style(self) -> Any:
            return _NS(unpolish=lambda *_a: None, polish=lambda *_a: None)

        def setVisible(self, v: bool) -> None:
            self._visible = bool(v)

        def isVisible(self) -> bool:
            return self._visible

        def setEnabled(self, v: bool) -> None:
            self._enabled = bool(v)

        def isEnabled(self) -> bool:
            return self._enabled

        def setToolTip(self, *_a: Any) -> None:
            pass

        def setCursor(self, *_a: Any) -> None:
            pass

        def unsetCursor(self) -> None:
            pass

        def show(self) -> None:
            self._visible = True
            self.showEvent(_QShowEvent())

        def hide(self) -> None:
            self._visible = False

        def raise_(self) -> None:
            pass

        def activateWindow(self) -> None:
            pass

        def update(self) -> None:
            pass

        def repaint(self) -> None:
            pass

        def close(self) -> None:
            self._visible = False

        def deleteLater(self) -> None:
            pass

        def setLayout(self, *_a: Any) -> None:
            pass

        def showEvent(self, _ev: Any) -> None:
            pass

        def closeEvent(self, _ev: Any) -> None:
            pass

    class _QDialog(_QWidget):
        def __init__(self, parent: Any = None, *_flags: Any) -> None:
            super().__init__(parent)
            self.rejected = _BoundSignal()

        def accept(self) -> None:
            self._visible = False

        def reject(self) -> None:
            self._visible = False
            self.rejected.emit()

    class _QFrame(_QWidget):
        Shape = _EnumGroup(NoFrame=0, StyledPanel=1)
        NoFrame = 0
        StyledPanel = 1

        def setFrameShape(self, *_a: Any) -> None:
            pass

    class _QLabel(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text

        def clear(self) -> None:
            self._text = ""

        def setText(self, t: str) -> None:
            self._text = str(t)

        def setPixmap(self, *_a: Any) -> None:
            pass

        def setScaledContents(self, *_a: Any) -> None:
            pass

        def text(self) -> str:
            return self._text

        def setWordWrap(self, *_a: Any) -> None:
            pass

        def setAlignment(self, *_a: Any) -> None:
            pass

        def setTextFormat(self, *_a: Any) -> None:
            pass

        def setOpenExternalLinks(self, *_a: Any) -> None:
            pass

        def setTextInteractionFlags(self, *_a: Any) -> None:
            pass

    class _QPushButton(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text
            self._checked = False
            self.clicked = _BoundSignal()

        def setCheckable(self, *_a: Any) -> None:
            pass

        def setChecked(self, v: bool) -> None:
            self._checked = bool(v)

        def isChecked(self) -> bool:
            return self._checked

        def click(self) -> None:
            if self._enabled:
                self.clicked.emit(False)

        def clear(self) -> None:
            self._text = ""

        def setText(self, t: str) -> None:
            self._text = str(t)

        def setPixmap(self, *_a: Any) -> None:
            pass

        def setScaledContents(self, *_a: Any) -> None:
            pass

        def text(self) -> str:
            return self._text

        def setDefault(self, *_a: Any) -> None:
            pass

        def setAutoDefault(self, *_a: Any) -> None:
            pass

    class _QCheckBox(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text
            self._checked = False
            self.toggled = _BoundSignal()
            self.stateChanged = _BoundSignal()

        def setChecked(self, v: bool) -> None:
            self._checked = bool(v)

        def isChecked(self) -> bool:
            return self._checked

        def blockSignals(self, *_a: Any) -> bool:
            return False

    class _QComboBox(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._items: List[Tuple[str, Any]] = []
            self._idx = -1
            self.currentIndexChanged = _BoundSignal()

        def addItem(self, label: str, data: Any = None) -> None:
            self._items.append((label, data))
            if self._idx < 0:
                self._idx = 0

        def count(self) -> int:
            return len(self._items)

        def itemData(self, i: int) -> Any:
            return self._items[i][1] if 0 <= i < len(self._items) else None

        def findData(self, val: Any) -> int:
            for idx, (_l, d) in enumerate(self._items):
                if d == val:
                    return idx
            return -1

        def setCurrentIndex(self, idx: int) -> None:
            self._idx = idx

        def currentIndex(self) -> int:
            return self._idx

        def currentData(self) -> Any:
            return self.itemData(self._idx)

        def blockSignals(self, *_a: Any) -> bool:
            return False

    class _QSlider(_QWidget):
        TickPosition = _EnumGroup()

        def __init__(self, *_args: Any) -> None:
            super().__init__()
            self._val = 0
            self.valueChanged = _BoundSignal()

        def setTickPosition(self, *_a: Any) -> None:
            pass

        def setTickInterval(self, *_a: Any) -> None:
            pass

        def setRange(self, *_a: Any) -> None:
            pass

        def setSingleStep(self, *_a: Any) -> None:
            pass

        def setPageStep(self, *_a: Any) -> None:
            pass

        def setValue(self, v: int) -> None:
            self._val = int(v)

        def value(self) -> int:
            return self._val

        def blockSignals(self, *_a: Any) -> bool:
            return False

    class _QSpinBox(_QWidget):
        def __init__(self, *_a: Any) -> None:
            super().__init__()
            self._val = 0
            self.valueChanged = _BoundSignal()

        def setRange(self, *_a: Any) -> None:
            pass

        def setSuffix(self, *_a: Any) -> None:
            pass

        def setValue(self, v: int) -> None:
            self._val = int(v)

        def value(self) -> int:
            return self._val

        def blockSignals(self, *_a: Any) -> bool:
            return False

    class _QLineEdit(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text
            self.textChanged = _BoundSignal()
            self.editingFinished = _BoundSignal()
            self.returnPressed = _BoundSignal()

        def clear(self) -> None:
            self._text = ""

        def setText(self, t: str) -> None:
            self._text = str(t)

        def setPixmap(self, *_a: Any) -> None:
            pass

        def setScaledContents(self, *_a: Any) -> None:
            pass

        def text(self) -> str:
            return self._text

        def setPlaceholderText(self, *_a: Any) -> None:
            pass

        def setMaxLength(self, *_a: Any) -> None:
            pass

        def blockSignals(self, *_a: Any) -> bool:
            return False

    class _QPlainTextEdit(_QWidget):
        LineWrapMode = _EnumGroup()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._text = ""

        def setReadOnly(self, *_a: Any) -> None:
            pass

        def setLineWrapMode(self, *_a: Any) -> None:
            pass

        def setPlainText(self, t: str) -> None:
            self._text = str(t)

        def toPlainText(self) -> str:
            return self._text

        def setFixedHeight(self, *_a: Any) -> None:
            pass

        def setFont(self, *_a: Any) -> None:
            pass

    class _QProgressBar(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._val = 0

        def setRange(self, *_a: Any) -> None:
            pass

        def setValue(self, v: int) -> None:
            self._val = int(v)

        def setFormat(self, *_a: Any) -> None:
            pass

        def setTextVisible(self, *_a: Any) -> None:
            pass

        def setFixedHeight(self, *_a: Any) -> None:
            pass

    class _QScrollArea(_QWidget):
        def setWidgetResizable(self, *_a: Any) -> None:
            pass

        def setFrameShape(self, *_a: Any) -> None:
            pass

        def setWidget(self, *_a: Any) -> None:
            pass

        def viewport(self) -> _QWidget:
            return _QWidget(self)

    class _QTabWidget(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._tabs: List[Tuple[Any, str]] = []

        def addTab(self, w: Any, title: str) -> int:
            self._tabs.append((w, title))
            return len(self._tabs) - 1

        def setDocumentMode(self, *_a: Any) -> None:
            pass

    class _Layout:
        def __init__(self, _parent: Any = None) -> None:
            pass

        def setContentsMargins(self, *_a: Any) -> None:
            pass

        def setSpacing(self, *_a: Any) -> None:
            pass

        def setHorizontalSpacing(self, *_a: Any) -> None:
            pass

        def setVerticalSpacing(self, *_a: Any) -> None:
            pass

        def setColumnStretch(self, *_a: Any) -> None:
            pass

        def addWidget(self, *_a: Any, **_k: Any) -> None:
            pass

        def addLayout(self, *_a: Any, **_k: Any) -> None:
            pass

        def addStretch(self, *_a: Any) -> None:
            pass

        def addSpacing(self, *_a: Any) -> None:
            pass

    class _QAction:
        def __init__(self, text: str = "") -> None:
            self._text = text
            self.triggered = _BoundSignal()

        def setCheckable(self, *_a: Any) -> None:
            pass

        def setChecked(self, *_a: Any) -> None:
            pass

        def setEnabled(self, *_a: Any) -> None:
            pass

        def setData(self, *_a: Any) -> None:
            pass

        def data(self) -> Any:
            return None

        def menu(self) -> Any:
            return None

    class _QMenu(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self.aboutToShow = _BoundSignal()
            self._actions: List[_QAction] = []

        def addAction(self, text: str) -> _QAction:
            act = _QAction(text)
            self._actions.append(act)
            return act

        def addMenu(self, title: str) -> "_QMenu":
            return _QMenu(self)

        def addSeparator(self) -> None:
            pass

        def clear(self) -> None:
            self._actions.clear()

        def removeAction(self, act: _QAction) -> None:
            if act in self._actions:
                self._actions.remove(act)

        def actions(self) -> List[_QAction]:
            return list(self._actions)

        def exec(self, *_a: Any) -> None:
            return None

    class _QSystemTrayIcon:
        Trigger = 3
        ActivationReason = _NS(Trigger=3)
        MessageIcon = _EnumGroup(Information=1, Warning=2, Critical=3)

        def __init__(self, *_a: Any) -> None:
            self.activated = _BoundSignal()

        @staticmethod
        def isSystemTrayAvailable() -> bool:
            return False

        def setToolTip(self, *_a: Any) -> None:
            pass

        def setContextMenu(self, *_a: Any) -> None:
            pass

        def show(self) -> None:
            pass

        def hide(self) -> None:
            pass

        def showMessage(self, *_a: Any) -> None:
            pass

    class _QApplication:
        _inst: Optional["_QApplication"] = None

        def __init__(self, _argv: Any = None) -> None:
            _QApplication._inst = self
            self._screen = _Screen(_QRect(0, 0, 1920, 1080), _QRect(0, 0, 1920, 1032))
            self.quit_called = False
            self.aboutToQuit = _BoundSignal()

        @staticmethod
        def instance() -> Optional["_QApplication"]:
            return _QApplication._inst

        def screens(self) -> List[_Screen]:
            return [self._screen]

        def primaryScreen(self) -> _Screen:
            return self._screen

        def setApplicationName(self, *_a: Any) -> None:
            pass

        def setQuitOnLastWindowClosed(self, *_a: Any) -> None:
            pass

        def setStyle(self, *_a: Any) -> None:
            pass

        def setStyleSheet(self, *_a: Any) -> None:
            pass

        @staticmethod
        def clipboard() -> Any:
            return _NS(setText=lambda _t: None)

        @staticmethod
        def quit() -> None:
            if _QApplication._inst is not None:
                _QApplication._inst.quit_called = True

    class _QShowEvent:
        pass

    class _QCloseEvent:
        def accept(self) -> None:
            pass

    class _QColor:
        def __init__(self, *_a: Any) -> None:
            pass

    class _QIcon:
        def __init__(self, *_a: Any) -> None:
            pass

        def isNull(self) -> bool:
            return True

    class _QImage:
        Format = _EnumGroup(Format_RGBA8888=1, Format_ARGB32_Premultiplied=2)
        Format_RGBA8888 = 1

        def __init__(self, *_a: Any) -> None:
            pass

        def fill(self, *_a: Any) -> None:
            pass

        def setDevicePixelRatio(self, *_a: Any) -> None:
            pass

        def scaled(self, *_a: Any) -> "_QImage":
            return self

        def mirrored(self, *_a: Any) -> "_QImage":
            return self

        def copy(self, *_a: Any) -> "_QImage":
            return self

    class _QPixmap:
        def __init__(self, *_a: Any) -> None:
            pass

        @staticmethod
        def fromImage(_im: Any) -> "_QPixmap":
            return _QPixmap()

        def isNull(self) -> bool:
            return False

        def width(self) -> int:
            return 64

        def height(self) -> int:
            return 64

        def setDevicePixelRatio(self, *_a: Any) -> None:
            pass

        def scaled(self, *_a: Any) -> "_QPixmap":
            return self

    class _QRadialGradient:
        def __init__(self, *_a: Any) -> None:
            pass

        def setColorAt(self, *_a: Any) -> None:
            pass

    class _QFont:
        def __init__(self, *_a: Any) -> None:
            pass

        def setBold(self, *_a: Any) -> None:
            pass

        def setPointSizeF(self, *_a: Any) -> None:
            pass

    class _QFontMetrics:
        def __init__(self, *_a: Any) -> None:
            pass

        def horizontalAdvance(self, t: str) -> int:
            return len(t) * 7

    class _QFontDatabase:
        SystemFont = _EnumGroup(FixedFont=1)
        FixedFont = 1

        @staticmethod
        def systemFont(*_a: Any) -> _QFont:
            return _QFont()

    class _QPainter:
        RenderHint = _EnumGroup(Antialiasing=1, SmoothPixmapTransform=2)

        def __init__(self, *_a: Any) -> None:
            pass

        def __getattr__(self, _name: str) -> Callable[..., None]:
            return lambda *_a: None

    qt = _NS(
        FramelessWindowHint=1,
        WindowStaysOnTopHint=2,
        Tool=4,
        WindowDoesNotAcceptFocus=8,
        WindowTransparentForInput=16,
        BypassWindowManagerHint=32,
        WA_TranslucentBackground=1,
        WA_ShowWithoutActivating=2,
        WA_DeleteOnClose=3,
        AlignCenter=1,
        AlignLeft=2,
        AlignRight=4,
        AlignVCenter=8,
        Horizontal=1,
        PointingHandCursor=1,
        OpenHandCursor=2,
        ClosedHandCursor=3,
        LeftButton=1,
        RightButton=2,
        NoPen=0,
        SmoothTransformation=1,
        FastTransformation=0,
        TextSelectableByMouse=1,
        QueuedConnection=1,
    )

    qt_core = types.ModuleType("PySide6.QtCore")
    qt_core.Qt = qt
    qt_core.QPoint = _QPoint
    qt_core.QPointF = _QPointF
    qt_core.QRect = _QRect
    qt_core.QRectF = _QRectF
    qt_core.QTimer = _QTimer
    qt_core.Signal = _SignalDesc
    qt_core.Slot = _slot

    class _QPalette:
        ColorRole = _EnumGroup()
        ColorGroup = _EnumGroup()

        def setColor(self, *_a: Any) -> None:
            pass

    qt_gui = types.ModuleType("PySide6.QtGui")
    qt_gui.QBrush = lambda *_a: None
    qt_gui.QCloseEvent = _QCloseEvent
    qt_gui.QColor = _QColor
    qt_gui.QCursor = _NS(pos=lambda: _QPoint(400, 300))
    qt_gui.QFont = _QFont
    qt_gui.QFontDatabase = _QFontDatabase
    qt_gui.QFontMetrics = _QFontMetrics
    qt_gui.QIcon = _QIcon
    qt_gui.QImage = _QImage
    qt_gui.QMouseEvent = object
    qt_gui.QPaintEvent = object
    qt_gui.QPainter = _QPainter
    qt_gui.QPalette = _QPalette
    qt_gui.QPen = lambda *_a: None
    qt_gui.QPixmap = _QPixmap
    qt_gui.QRadialGradient = _QRadialGradient
    qt_gui.QShowEvent = _QShowEvent

    qt_widgets = types.ModuleType("PySide6.QtWidgets")
    qt_widgets.QApplication = _QApplication
    qt_widgets.QCheckBox = _QCheckBox
    qt_widgets.QComboBox = _QComboBox
    qt_widgets.QDialog = _QDialog
    qt_widgets.QFrame = _QFrame
    qt_widgets.QGridLayout = _Layout
    qt_widgets.QHBoxLayout = _Layout
    qt_widgets.QLabel = _QLabel
    qt_widgets.QLineEdit = _QLineEdit
    qt_widgets.QMenu = _QMenu
    qt_widgets.QPlainTextEdit = _QPlainTextEdit
    qt_widgets.QProgressBar = _QProgressBar
    qt_widgets.QPushButton = _QPushButton
    qt_widgets.QScrollArea = _QScrollArea
    qt_widgets.QSlider = _QSlider
    qt_widgets.QSpinBox = _QSpinBox
    qt_widgets.QSystemTrayIcon = _QSystemTrayIcon
    qt_widgets.QTabWidget = _QTabWidget
    qt_widgets.QVBoxLayout = _Layout
    qt_widgets.QWidget = _QWidget

    root = types.ModuleType("PySide6")
    root.QtCore = qt_core
    root.QtGui = qt_gui
    root.QtWidgets = qt_widgets

    return {
        "PySide6": root,
        "PySide6.QtCore": qt_core,
        "PySide6.QtGui": qt_gui,
        "PySide6.QtWidgets": qt_widgets,
    }


# ---------------------------------------------------------------------------
# 1. Hotkeys & HiDPI Rect Scaling
# ---------------------------------------------------------------------------


def test_win_hotkey_parsing_and_hidpi_rect_scaling() -> None:
    canon, mods, vk = platform_win.parse_windows_hotkey(
        "ctrl+alt+m", platform_linux.parse_hotkey_spec
    )
    assert canon == "Ctrl+Alt+M"
    assert mods == (platform_win._MOD_CONTROL | platform_win._MOD_ALT)
    assert vk == ord("M")

    canon_w, mods_w, vk_w = platform_win.parse_windows_hotkey(
        "Super+Space", platform_linux.parse_hotkey_spec
    )
    assert canon_w == "Super+Space"
    assert mods_w == platform_win._MOD_WIN
    assert vk_w == 0x20

    canon_f, mods_f, vk_f = platform_win.parse_windows_hotkey(
        "Alt+F12", platform_linux.parse_hotkey_spec
    )
    assert canon_f == "Alt+F12"
    assert mods_f == platform_win._MOD_ALT
    assert vk_f == 0x7B

    with pytest.raises(ValueError):
        platform_win.parse_windows_hotkey("M", platform_linux.parse_hotkey_spec)
    with pytest.raises(ValueError):
        platform_win.parse_windows_hotkey("Ctrl+DoesNotExist", platform_linux.parse_hotkey_spec)

    # Logical DIP scaling at 100%, 125%, 150%, 200% DPI
    assert platform_win._win_rect_to_logical(0, 0, 1920, 1080, 96) == (0, 0, 1920, 1080)
    assert platform_win._win_rect_to_logical(0, 0, 2400, 1350, 120) == (0, 0, 1920, 1080)
    assert platform_win._win_rect_to_logical(0, 0, 2880, 1620, 144) == (0, 0, 1920, 1080)
    assert platform_win._win_rect_to_logical(192, 96, 2112, 1176, 192) == (96, 48, 960, 540)


# ---------------------------------------------------------------------------
# 2. Win32 Foreground Window Bounds, Filtering & Fullscreen Detection
# ---------------------------------------------------------------------------


def test_win_foreground_window_rect_filtering_and_dpi(monkeypatch: pytest.MonkeyPatch) -> None:
    state: Dict[str, Any] = {
        "hwnd": 1001,
        "visible": 1,
        "iconic": 0,
        "cloaked": 0,
        "cls": "Notepad",
        "title": "notes.txt",
        "dwm_rect": (0, 0, 2880, 1620),
        "dpi": 144,  # 150%
    }

    class FakeUser32:
        def GetForegroundWindow(self) -> int:
            return state["hwnd"]

        def IsWindowVisible(self, _hwnd: int) -> int:
            return state["visible"]

        def IsIconic(self, _hwnd: int) -> int:
            return state["iconic"]

        def GetClassNameW(self, _hwnd: int, buf: Any, n: int) -> int:
            txt = state["cls"][: max(0, n - 1)]
            buf.value = txt
            return len(txt)

        def GetWindowRect(self, _hwnd: int, rect_ptr: Any) -> int:
            r = rect_ptr._obj
            r.left, r.top, r.right, r.bottom = state["dwm_rect"]
            return 1

        def GetDpiForWindow(self, _hwnd: int) -> int:
            return state["dpi"]

        def GetWindowTextW(self, _hwnd: int, buf: Any, n: int) -> int:
            txt = state["title"][: max(0, n - 1)]
            buf.value = txt
            return len(txt)

    class FakeDwm:
        def DwmGetWindowAttribute(self, _hwnd: int, attr: int, ptr: Any, _size: int) -> int:
            if attr == platform_win._DWMWA_CLOAKED:
                ptr._obj.value = state["cloaked"]
                return 0
            if attr == platform_win._DWMWA_EXTENDED_FRAME_BOUNDS:
                r = ptr._obj
                r.left, r.top, r.right, r.bottom = state["dwm_rect"]
                return 0
            return -1

    monkeypatch.setattr(platform_win, "_wintypes", _make_fake_wintypes())
    monkeypatch.setattr(platform_win, "_win32_libs", lambda: (FakeUser32(), object(), FakeDwm()))

    # 150% DPI 2880x1620 physical -> 1920x1080 logical -> fullscreen on 1920x1080 monitor
    rect = platform_win.get_foreground_window_rect(self_win_id=9999)
    assert rect is not None
    assert (rect.x, rect.y, rect.width, rect.height, rect.window_id, rect.title) == (
        0,
        0,
        1920,
        1080,
        1001,
        "notes.txt",
    )
    mon = MonitorRect(left=0, top=0, right=1920, bottom=1080, taskbar_y=1032, top_panel_y=0)
    bounds = ScreenBounds(left=0, top=0, right=1920, bottom=1080, taskbar_y=1032, top_panel_y=0, monitors=[mon])
    w_rect = platform_linux.WindowRect(
        x=rect.x, y=rect.y, width=rect.width, height=rect.height, window_id=rect.window_id, title=rect.title
    )
    assert platform_linux.is_window_fullscreen(w_rect, bounds) is True

    # Ignore self window
    assert platform_win.get_foreground_window_rect(self_win_id=1001) is None

    # Ignore minimized window
    state["iconic"] = 1
    assert platform_win.get_foreground_window_rect(self_win_id=9999) is None
    state["iconic"] = 0

    # Ignore cloaked UWP background window
    state["cloaked"] = 1
    assert platform_win.get_foreground_window_rect(self_win_id=9999) is None
    state["cloaked"] = 0

    # Ignore taskbar / desktop shells
    for shell_cls in ("Shell_TrayWnd", "Progman", "WorkerW"):
        state["cls"] = shell_cls
        assert platform_win.get_foreground_window_rect(self_win_id=9999) is None


# ---------------------------------------------------------------------------
# 3. Win32 Thread-Isolated Global Hotkey Loop
# ---------------------------------------------------------------------------


def test_win_global_hotkey_register_trigger_conflict_and_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    msg_q: "queue.Queue[Tuple[int, int, int]]" = queue.Queue()
    calls: List[Tuple[str, Any]] = []
    fail_next = {"code": 0}
    last_err = {"val": 0}

    class FakeUser32:
        def PeekMessageW(self, *_a: Any) -> int:
            return 0

        def GetMessageW(self, msg_ptr: Any, *_a: Any) -> int:
            message, wp, lp = msg_q.get()
            if message == platform_win._WM_QUIT:
                return 0
            m = msg_ptr._obj
            m.message = message
            m.wParam = wp
            m.lParam = lp
            return 1

        def PostThreadMessageW(self, _tid: int, message: int, wp: int, lp: int) -> int:
            msg_q.put((message, wp, lp))
            return 1

        def RegisterHotKey(self, _hwnd: Any, hid: int, mods: int, vk: int) -> int:
            calls.append(("reg", (hid, mods, vk)))
            if fail_next["code"]:
                last_err["val"] = fail_next["code"]
                fail_next["code"] = 0
                return 0
            last_err["val"] = 0
            return 1

        def UnregisterHotKey(self, _hwnd: Any, hid: int) -> int:
            calls.append(("unreg", hid))
            return 1

    class FakeKernel32:
        def GetCurrentThreadId(self) -> int:
            return 4242

        def GetLastError(self) -> int:
            return last_err["val"]

    monkeypatch.setattr(platform_win, "_wintypes", _make_fake_wintypes())
    monkeypatch.setattr(platform_win, "_win32_libs", lambda: (FakeUser32(), FakeKernel32(), None))

    hk = platform_win.WindowsGlobalHotkey("Ctrl+Alt+M")
    try:
        assert hk.available is True
        assert hk.bound is True
        assert hk.spec == "Ctrl+Alt+M"
        assert (
            "reg",
            (
                1,
                platform_win._MOD_CONTROL | platform_win._MOD_ALT | platform_win._MOD_NOREPEAT,
                ord("M"),
            ),
        ) in calls

        # Trigger WM_HOTKEY
        msg_q.put((platform_win._WM_HOTKEY, 1, 0))
        deadline = time.monotonic() + 1.0
        while not hk.poll_triggered() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert hk.poll_triggered() is False  # single-shot clear

        # Simulate shortcut conflict (1409)
        fail_next["code"] = 1409
        ok, err_msg = hk.rebind("Ctrl+Shift+P")
        assert ok is False
        assert "already registered" in err_msg.lower()
        assert hk.bound is False

        # Rebind cleanly to another combo
        ok2, _msg2 = hk.rebind("Ctrl+Alt+K")
        assert ok2 is True
        assert hk.bound is True
        assert hk.spec == "Ctrl+Alt+K"
    finally:
        hk.close()

    assert hk.bound is False
    assert hk.available is False
    assert ("unreg", 1) in calls


# ---------------------------------------------------------------------------
# 4. Token-Authenticated Windows Loopback IPC Server & Duplicate Guard
# ---------------------------------------------------------------------------


def test_win_ipc_server_roundtrip_auth_duplicate_and_stale_recovery(tmp_path: Path) -> None:
    state_path = tmp_path / "ipc.json"
    srv = platform_win.WindowsIpcServer(state_path=state_path)
    try:
        assert srv.available is True
        assert state_path.is_file()
        state_data = json.loads(state_path.read_text(encoding="utf-8"))
        port = int(state_data["port"])

        # Reject bogus token payload
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as bad_sock:
            bad_sock.sendall(b"wrongtoken toggle_hide\n")
        time.sleep(0.05)
        assert srv.poll_commands() == []

        # Duplicate server detects live instance and steps aside
        dup = platform_win.WindowsIpcServer(state_path=state_path)
        assert dup.available is False
        time.sleep(0.03)
        assert srv.poll_commands() == []

        # Authorized command round-trip
        assert platform_win.send_windows_ipc_command("toggle_hide", state_path=state_path) is True
        deadline = time.monotonic() + 1.0
        cmds: List[str] = []
        while time.monotonic() < deadline and not cmds:
            cmds = srv.poll_commands()
            if not cmds:
                time.sleep(0.01)
        assert cmds == ["toggle_hide"]
    finally:
        srv.close()

    assert not state_path.exists()

    # Stale ipc.json pointing to closed port is recovered automatically
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        dead_port = int(s.getsockname()[1])
    state_path.write_text(json.dumps({"port": dead_port, "pid": 999999, "token": "old"}), encoding="utf-8")
    assert platform_win.send_windows_ipc_command("show", state_path=state_path, timeout=0.2) is False

    srv2 = platform_win.WindowsIpcServer(state_path=state_path)
    try:
        assert srv2.available is True
        assert platform_win.send_windows_ipc_command("show", state_path=state_path) is True
        deadline2 = time.monotonic() + 1.0
        cmds2: List[str] = []
        while time.monotonic() < deadline2 and not cmds2:
            cmds2 = srv2.poll_commands()
            if not cmds2:
                time.sleep(0.01)
        assert cmds2 == ["show"]
    finally:
        srv2.close()

    # Explicit UNIX socket path still yields unavailable when AF_UNIX is missing
    if getattr(socket, "AF_UNIX", None) is None:
        unix_like = platform_linux.IpcServer(socket_path=tmp_path / "cat.sock")
        assert unix_like.available is False


# ---------------------------------------------------------------------------
# 5. Windows Registry Autostart, %APPDATA% Config & Cleanup
# ---------------------------------------------------------------------------


def test_win_autostart_registry_config_path_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: Dict[Tuple[str, str], str] = {}

    class FakeRegKey:
        def __init__(self, subkey: str) -> None:
            self._subkey = subkey

        def __enter__(self) -> "FakeRegKey":
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

    class FakeWinreg:
        HKEY_CURRENT_USER = object()
        KEY_READ = 1
        KEY_SET_VALUE = 2
        REG_SZ = 1

        def OpenKey(self, _root: Any, subkey: str, _res: int, _acc: int) -> FakeRegKey:
            if not any(sk == subkey for sk, _ in store):
                raise FileNotFoundError(subkey)
            return FakeRegKey(subkey)

        def CreateKeyEx(self, _root: Any, subkey: str, _res: int, _acc: int) -> FakeRegKey:
            return FakeRegKey(subkey)

        def QueryValueEx(self, key: FakeRegKey, name: str) -> Tuple[str, int]:
            k = (key._subkey, name)
            if k not in store:
                raise FileNotFoundError(name)
            return store[k], self.REG_SZ

        def SetValueEx(self, key: FakeRegKey, name: str, _res: int, _tp: int, val: str) -> None:
            store[(key._subkey, name)] = str(val)

        def DeleteValue(self, key: FakeRegKey, name: str) -> None:
            k = (key._subkey, name)
            if k not in store:
                raise FileNotFoundError(name)
            del store[k]

    monkeypatch.setattr(platform_win, "os", types.SimpleNamespace(**{
        **{k: getattr(os, k) for k in dir(os) if not k.startswith("_")},
        "name": "nt",
        "environ": {
            "APPDATA": str(tmp_path / "Roam"),
            "LOCALAPPDATA": str(tmp_path / "Local"),
        },
    }))
    monkeypatch.setattr(platform_win, "winreg", FakeWinreg())

    assert platform_win.is_windows_autostart_enabled() is False
    assert platform_win.set_windows_autostart(True) is True
    assert platform_win.is_windows_autostart_enabled() is True
    val = store[(platform_win._WINDOWS_RUN_KEY, platform_win._WINDOWS_RUN_VALUE)]
    assert "MikuDesktopCat" in platform_win._WINDOWS_RUN_VALUE
    assert "launcher.py" in val or "Miku.exe" in val
    assert platform_win.refresh_windows_autostart_if_enabled() is True

    # Frozen .exe autostart command quotes executable cleanly
    fake_exe = tmp_path / "Miku.exe"
    fake_exe.write_bytes(b"MZ")
    monkeypatch.setattr(platform_win.sys, "frozen", True, raising=False)
    monkeypatch.setattr(platform_win.sys, "executable", str(fake_exe))
    assert platform_win.set_windows_autostart(True) is True
    assert store[(platform_win._WINDOWS_RUN_KEY, platform_win._WINDOWS_RUN_VALUE)] == f'"{fake_exe.resolve()}"'

    # Config & IPC cleanup
    appdata_dir = tmp_path / "Roam" / "linux-cat-pet"
    local_dir = tmp_path / "Local" / "linux-cat-pet"
    appdata_dir.mkdir(parents=True)
    local_dir.mkdir(parents=True)
    (appdata_dir / "config.json").write_text("{}", encoding="utf-8")
    (local_dir / "ipc.json").write_text("{}", encoding="utf-8")

    removed, errors = platform_win.cleanup_windows_user_data(
        appdata_dir=appdata_dir, local_dir=local_dir, clean_registry=True
    )
    assert errors == []
    assert not appdata_dir.exists()
    assert not local_dir.exists()
    assert platform_win.is_windows_autostart_enabled() is False
    assert any("Run" in r for r in removed)

    # config.get_config_path() obeys XDG_CONFIG_HOME first, else APPDATA on Windows
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg_cfg"))
    assert config_mod.get_config_path() == tmp_path / "xdg_cfg" / "linux-cat-pet" / "config.json"

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(
        config_mod,
        "os",
        types.SimpleNamespace(name="nt", environ={"APPDATA": str(tmp_path / "WinRoam")}),
    )
    assert config_mod.get_config_path() == tmp_path / "WinRoam" / "linux-cat-pet" / "config.json"


# ---------------------------------------------------------------------------
# 6. Safe Zip Extraction & Portable Windows Updater Script Generation
# ---------------------------------------------------------------------------


def test_win_zip_safe_extract_and_updater_ps1(tmp_path: Path) -> None:
    # Zip Slip path traversal rejected
    bad_zip = tmp_path / "bad_traversal.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "nope")
    ok, msg = platform_win.safe_extract_zip(bad_zip, tmp_path / "out1")
    assert ok is False
    assert "traversal" in msg.lower() or "unsafe" in msg.lower()

    # Drive-letter absolute entry rejected
    bad_drive_zip = tmp_path / "bad_drive.zip"
    with zipfile.ZipFile(bad_drive_zip, "w") as zf:
        zf.writestr("C:\\evil.txt", "nope")
    ok2, _msg2 = platform_win.safe_extract_zip(bad_drive_zip, tmp_path / "out2")
    assert ok2 is False

    # Symlink encoded in Unix external_attr rejected
    bad_sym_zip = tmp_path / "bad_sym.zip"
    with zipfile.ZipFile(bad_sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("Miku/link")
        zi.external_attr = (0o120777) << 16
        zf.writestr(zi, "target")
    ok3, msg3 = platform_win.safe_extract_zip(bad_sym_zip, tmp_path / "out3")
    assert ok3 is False
    assert "symlink" in msg3.lower()

    # Valid release-style archive with single top-level Miku/ directory
    good_zip = tmp_path / "miku-windows-x86_64.zip"
    with zipfile.ZipFile(good_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Miku/Miku.exe", b"MZ_FAKE_NEW")
        zf.writestr("Miku/_internal/assets/manifest.json", "{}")

    install_dir = tmp_path / "InstalledMiku"
    install_dir.mkdir()
    (install_dir / "Miku.exe").write_bytes(b"MZ_FAKE_OLD")

    ok4, relaunch_argv, status = platform_win.apply_winzip_update_and_prepare_relaunch(
        good_zip, install_dir, argv=["--settings"], pid=999999
    )
    assert ok4 is True, status
    assert relaunch_argv[-2] == "-File"
    ps_script = Path(relaunch_argv[-1])
    try:
        assert ps_script.is_file()
        script_txt = ps_script.read_text(encoding="utf-8")
        assert "$WaitPid = 999999" in script_txt
        assert "Set-Location" in script_txt
        assert "Move-Item" in script_txt
        assert "Copy-Item" in script_txt
        assert "--settings" in script_txt
        # Validate script syntax with real PowerShell AST parser when available
        ps_bin = shutil.which("powershell") or shutil.which("pwsh")
        if ps_bin:
            check = subprocess.run(
                [
                    ps_bin,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile('{ps_script}', [ref]$null, [ref]$e); if ($e.Count -gt 0) {{ $e; exit 1 }}",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert check.returncode == 0, check.stderr or check.stdout

            # On Windows, execute real swap even when PowerShell inherits CWD inside install_dir
            if os.name == "nt":
                test_ps = tmp_path / "run_swap.ps1"
                lines_no_launch = [
                    ln for ln in script_txt.splitlines() if "Start-Process" not in ln and "PSCommandPath" not in ln
                ]
                test_ps.write_text("\n".join(lines_no_launch) + "\n", encoding="utf-8")
                res = subprocess.run(
                    [ps_bin, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(test_ps)],
                    cwd=str(install_dir),
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                assert res.returncode == 0, res.stderr or res.stdout
                assert (install_dir / "Miku.exe").read_bytes() == b"MZ_FAKE_NEW"
                assert (install_dir / "_internal" / "assets" / "manifest.json").read_text(encoding="utf-8") == "{}"
    finally:
        # Clean staging dir and script generated by apply_winzip_update_and_prepare_relaunch
        ps_script.unlink(missing_ok=True)
        for p in tmp_path.glob(f".{install_dir.name}.upd_*"):
            shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------------------
# 7. Platform Dispatch, Release Asset Selection, Hotkey Info & WinSound
# ---------------------------------------------------------------------------


def test_win_install_mode_release_selection_hotkey_info_and_sound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "PortableMiku"
    install_dir.mkdir()
    exe_file = install_dir / "Miku.exe"
    exe_file.write_bytes(b"MZ")

    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.delenv("SNAP", raising=False)
    monkeypatch.setattr(platform_linux.sys, "frozen", True, raising=False)
    monkeypatch.setattr(platform_linux.sys, "executable", str(exe_file))

    info = platform_linux.detect_install_mode()
    assert info.mode == "winzip"
    assert info.writable is True

    # Non-.exe frozen binary preserves Linux "tarball" detection
    linux_bin = install_dir / "miku"
    linux_bin.write_bytes(b"\x7fELF")
    monkeypatch.setattr(platform_linux.sys, "executable", str(linux_bin))
    info_linux = platform_linux.detect_install_mode()
    assert info_linux.mode == "tarball"

    assets = {
        "Miku-x86_64.AppImage": "https://example.invalid/appimage",
        "miku-linux-x86_64.tar.gz": "https://example.invalid/tarball",
        "miku-windows-x86_64.zip": "https://example.invalid/winzip",
    }
    assert platform_linux._select_release_asset(assets, "x86_64", "winzip") == (
        "miku-windows-x86_64.zip",
        "https://example.invalid/winzip",
    )

    # get_hotkey_setup_info reports native_windows_supported cleanly
    monkeypatch.setattr(platform_linux, "detect_linux_session", _win_session)
    hk_info = platform_linux.get_hotkey_setup_info("Ctrl+Alt+M")
    assert hk_info["valid"] is True
    assert hk_info["native_windows_supported"] is True
    assert hk_info["native_x11_supported"] is False
    assert hk_info["supports_one_click"] is False
    assert "Windows native global hotkey" in hk_info["instructions"]

    # SoundEngine uses winsound asynchronously and purges on cleanup()
    import cat_pet.sound as sound_mod

    played: List[Tuple[Any, int]] = []
    fake_winsound = types.SimpleNamespace(
        SND_FILENAME=0x20000,
        SND_ASYNC=0x0001,
        SND_NODEFAULT=0x0002,
        SND_PURGE=0x0040,
        PlaySound=lambda src, flags: played.append((src, flags)),
    )
    monkeypatch.setattr(sound_mod.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sound_mod, "_winsound", fake_winsound)
    eng = SoundEngine(enabled=True, volume=0.6)
    try:
        eng.play("portal_in")
        assert eng._windows_active is True
        assert len(played) == 1
        assert isinstance(played[0][0], str) and played[0][0].endswith(".wav")
        assert played[0][1] == (0x20000 | 0x0001 | 0x0002)
    finally:
        eng.cleanup()
    assert played[-1] == (None, 0x0040)


# ---------------------------------------------------------------------------
# 8. Mocked Qt Settings & Overlay Integration on Windows Session
# ---------------------------------------------------------------------------


def test_win_backend_qt_and_settings_ui_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(platform_linux, "detect_linux_session", _win_session)
    monkeypatch.setattr(platform_linux, "get_hotkey_setup_info", lambda spec: {
        "valid": True,
        "error": "",
        "hotkey": spec,
        "command": '"Miku.exe" --toggle-hide',
        "session_type": "",
        "compositor": "unknown",
        "native_x11_supported": False,
        "native_windows_supported": True,
        "supports_one_click": False,
        "portal_global_shortcuts": False,
        "snippet": '"Miku.exe" --toggle-hide',
        "snippets": {},
        "instructions": "Windows native global hotkey (Ctrl+Alt+M) is supported directly.",
    })
    monkeypatch.setattr(platform_linux, "is_autostart_enabled", lambda _p=None: False)
    monkeypatch.setattr(platform_linux, "refresh_autostart_if_enabled", lambda *_a, **_k: False)
    monkeypatch.setattr(platform_linux, "is_gnome_extension_active", lambda: None)

    from cat_pet.sprites import SpriteLibrary

    qt_mods = _build_minimal_pyside6()
    with _scoped_qt_modules(qt_mods):
        ui_mod = importlib.import_module("cat_pet.ui_settings_qt")
        bqt = importlib.import_module("cat_pet.backend_qt")

        monkeypatch.setattr(ui_mod, "detect_linux_session", _win_session)
        monkeypatch.setattr(ui_mod, "detect_install_mode", lambda: platform_linux.InstallInfo(
            mode="winzip", arch="x86_64", install_path=tmp_path, writable=True, reason=""
        ))
        monkeypatch.setattr(ui_mod, "get_hotkey_setup_info", platform_linux.get_hotkey_setup_info)

        cfg = config_mod.PetConfig(pet_name="Miku", sound_enabled=False, auto_check_updates=False)
        dlg = ui_mod.MikuSettingsDialog(
            cfg,
            on_config_changed=lambda _c, _r: None,
            on_toggle_autostart=lambda _e: False,
            on_test_sound=lambda _k: None,
            on_rebind_hotkey=lambda s: (True, s),
            on_setup_wayland_hotkey=lambda s: (False, s),
            on_check_updates=lambda: None,
            on_install_update=lambda: None,
        )
        dlg.sync_state(
            cfg,
            total_pets=cfg.total_pets,
            autostart_enabled=False,
            install_info=platform_linux.InstallInfo(
                mode="winzip", arch="x86_64", install_path=tmp_path, writable=True, reason=""
            ),
            hotkey_status="Global hotkey bound to Ctrl+Alt+M",
            gnome_ext_active=None,
        )
        assert dlg._bind_de_btn.isVisible() is False
        assert dlg._bind_de_btn.isEnabled() is False
        assert dlg._gnome_badge.text() == "Windows (Not Needed)"
        assert [b.text() for b in dlg._nav_buttons] == [
            "General",
            "Behavior",
            "Sound && Music",
            "Hotkeys && Portal",
            "Updates && About",
        ]
        qss = ui_mod._build_stylesheet()
        assert "ui_check.png" in qss and "ui_chevron_down.png" in qss
        dlg._fps_inc_btn.click()
        assert dlg._fps_spin.value() == 35
        dlg._fps_dec_btn.click()
        assert dlg._fps_spin.value() == 30

        # Verify CatOverlayWidget wires Windows hotkey, topmost assertions & context menu topmost
        topmost_calls: List[int] = []
        created_hotkeys: List[Any] = []

        class _FakeHotkey:
            def __init__(self, spec: str) -> None:
                self.available = True
                self.bound = True
                self.spec = spec
                self.last_error = ""
                created_hotkeys.append(self)

            def rebind(self, spec: str) -> Tuple[bool, str]:
                self.spec = spec
                return True, f"Bound {spec}"

            def poll_triggered(self) -> bool:
                return False

            def close(self) -> None:
                pass

        monkeypatch.setattr(bqt, "detect_linux_session", _win_session)
        monkeypatch.setattr(bqt, "create_windows_hotkey", lambda spec: _FakeHotkey(spec))
        monkeypatch.setattr(bqt, "assert_windows_topmost", lambda wid: topmost_calls.append(wid))
        monkeypatch.setattr(bqt, "ActiveWindowProbe", lambda *_a, **_k: types.SimpleNamespace(
            set_self_window_id=lambda _w: None, query=lambda: None, close=lambda: None
        ))
        monkeypatch.setattr(bqt, "MprisMusicProbe", lambda *_a, **_k: types.SimpleNamespace(
            query=lambda: (False, ""), close=lambda: None
        ))
        monkeypatch.setattr(bqt, "IpcServer", lambda *_a, **_k: types.SimpleNamespace(
            poll_commands=lambda: [], close=lambda: None
        ))
        monkeypatch.setattr(bqt, "is_autostart_enabled", lambda _p=None: False)
        monkeypatch.setattr(bqt, "refresh_autostart_if_enabled", lambda *_a, **_k: False)
        monkeypatch.setattr(bqt, "detect_install_mode", lambda: platform_linux.InstallInfo(
            mode="winzip", arch="x86_64", install_path=tmp_path, writable=True, reason=""
        ))

        app = qt_mods["PySide6.QtWidgets"].QApplication([])
        library = SpriteLibrary(PROJECT_ROOT / "assets")
        overlay = bqt.CatOverlayWidget(library, cfg)
        try:
            assert len(created_hotkeys) == 1
            overlay.show()
            assert len(topmost_calls) >= 1

            prev_calls = len(topmost_calls)
            overlay._show_context_menu(qt_mods["PySide6.QtCore"].QPoint(100, 100))
            assert len(topmost_calls) > prev_calls

            # Verify Windows update relaunch spawns without close_fds and with CREATE_NO_WINDOW
            popen_calls: List[Tuple[Any, Dict[str, Any]]] = []
            monkeypatch.setattr(
                bqt,
                "os",
                types.SimpleNamespace(
                    **{
                        **{k: getattr(os, k) for k in dir(os) if not k.startswith("_")},
                        "name": "nt",
                    }
                ),
            )
            monkeypatch.setattr(bqt.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
            monkeypatch.setattr(
                bqt.subprocess,
                "Popen",
                lambda argv, **kw: popen_calls.append((argv, kw)) or None,
            )
            overlay._update_install_in_flight = True
            overlay._on_update_download_done((True, ["powershell.exe", "-File", "upd.ps1"], "ok", True))
            assert len(popen_calls) == 1
            assert "close_fds" not in popen_calls[0][1]
            assert popen_calls[0][1].get("creationflags") == 0x08000000
            assert bool(popen_calls[0][1].get("cwd"))
        finally:
            overlay.cleanup()
