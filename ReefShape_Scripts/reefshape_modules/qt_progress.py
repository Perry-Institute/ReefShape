"""
A reefshape_core.Reporter that drives a QProgressDialog safely.

When a script runs from Metashape's menu, Metashape calls the progress
callback of a processing call (exportRaster, importRaster, ...) from its
worker threads. Qt widgets may only be touched from the GUI thread: updating
a progress dialog from a worker floods the console with "QObject::setParent:
Cannot set parent, new parent is in a different thread" and can hang or
crash. So the callback here only records the percentage and checks a cancel
flag; the dialog is updated on the GUI thread, directly when the callback
happens to run there and otherwise by a timer.
"""

from PySide2 import QtCore, QtWidgets

from reefshape_modules.reefshape_core import Reporter


class ProgressCancelled(Exception):
    """Raised from a progress callback to stop the running Metashape call."""


class ProgressDialogReporter(Reporter):

    def __init__(self, progress_dialog, label_format="{index} of {total}\n{name}"):
        self.progress_dialog = progress_dialog
        self.label_format = label_format
        self._percent = 0
        self._shown = -1
        self._cancelled = False
        progress_dialog.canceled.connect(self._on_cancel)
        self._timer = QtCore.QTimer(progress_dialog)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()

    @property
    def cancelled(self):
        return self._cancelled

    @staticmethod
    def _on_gui_thread():
        app = QtWidgets.QApplication.instance()
        return app is not None and QtCore.QThread.currentThread() == app.thread()

    def _on_cancel(self):
        self._cancelled = True

    def _refresh(self):
        """GUI thread only: push the latest percentage into the dialog."""
        if self.progress_dialog.wasCanceled():
            self._cancelled = True
        if self._percent != self._shown:
            self._shown = self._percent
            self.progress_dialog.setValue(self._shown)

    def _check_cancel(self):
        if self._on_gui_thread() and self.progress_dialog.wasCanceled():
            self._cancelled = True
        if self._cancelled:
            # Raised inside Metashape's progress callback, which stops the
            # call in flight.
            raise ProgressCancelled()

    def step(self, name, index=None, total=None):
        super().step(name, index, total)
        self._percent = 0
        if self._on_gui_thread():
            self.progress_dialog.setLabelText(
                self.label_format.format(index=index, total=total, name=name)
                if index and total else name)
            self._refresh()
            QtWidgets.QApplication.processEvents()
        self._check_cancel()

    def progress(self, percent):
        self._percent = max(0, min(100, int(percent)))
        if self._on_gui_thread():
            self._refresh()
            QtWidgets.QApplication.processEvents()
        self._check_cancel()

    def stop(self):
        self._timer.stop()
