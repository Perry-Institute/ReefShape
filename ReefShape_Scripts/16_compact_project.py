"""
Compact Project
Will Greene, Perry Institute for Marine Science

Shrinks a finished project for long-term storage. For the timepoints (chunks)
you tick it removes key points, depth maps and orthophotos, replaces DEMs
finer than 2 mm with 2 mm copies, and deletes leftover files in the project's
.files folder that nothing references any more. Orthomosaics, meshes, point
clouds and markers are kept.

The dialog lists every timepoint with what it holds and how big it is, so
you can see where the space is going before deciding.

The work itself is reefshape_compact.compact_project; this file is the dialog.
Replaces the older Clean Project tool, which did the first three removals on
the active chunk only.
"""

import os

import Metashape
from PySide2 import QtCore, QtGui, QtWidgets

from reefshape_modules import project_files, reefshape_compact, reefshape_core
from reefshape_modules.project_files import human
from reefshape_modules.qt_progress import ProgressCancelled, ProgressDialogReporter

_NONE = "—"


class CompactProjectDlg(QtWidgets.QDialog):

    COLUMNS = ["Timepoint", "Key points", "Depth maps", "Orthophotos",
               "Fine DEMs", "Unreferenced", "Saves"]
    COL_CHUNK, COL_KEYPOINTS, COL_DEPTH, COL_ORTHO, COL_DEM, COL_UNREF, COL_SAVES = range(7)

    def __init__(self, parent, summary):
        QtWidgets.QDialog.__init__(self, parent)
        self.setWindowTitle("Compact Project")
        self.setMinimumWidth(820)
        self.doc = Metashape.app.document
        self.summary = summary
        self.settings = QtCore.QSettings("ReefShape", "CompactProject")

        layout = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel(
            "Shrinks the project for storage by removing data that is no "
            "longer needed once processing is finished. Orthomosaics, meshes, "
            "point clouds and markers are kept. The project is saved "
            "afterwards and the removal cannot be undone.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # ---- Timepoints ----
        box = QtWidgets.QGroupBox("Timepoints")
        box_layout = QtWidgets.QVBoxLayout(box)
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_CHUNK, QtWidgets.QHeaderView.Stretch)
        for col in range(1, len(self.COLUMNS)):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeToContents)
        box_layout.addWidget(self.table)
        row = QtWidgets.QHBoxLayout()
        select_all = QtWidgets.QPushButton("Select all")
        select_all.clicked.connect(lambda: self._set_all(True))
        select_none = QtWidgets.QPushButton("Select none")
        select_none.clicked.connect(lambda: self._set_all(False))
        row.addWidget(select_all)
        row.addWidget(select_none)
        row.addStretch(1)
        box_layout.addLayout(row)
        layout.addWidget(box)

        # ---- What to remove ----
        opts = QtWidgets.QGroupBox("Remove")
        grid = QtWidgets.QGridLayout(opts)
        self.check_keypoints = QtWidgets.QCheckBox("Key points (only needed to add photos to the alignment)")
        self.check_depth = QtWidgets.QCheckBox("Depth maps (only needed to rebuild the mesh or point cloud)")
        self.check_ortho = QtWidgets.QCheckBox("Orthophotos (only needed to edit orthomosaic seamlines; the orthomosaics stay)")
        self.check_dem = QtWidgets.QCheckBox("Downsample DEMs finer than")
        self.spin_dem = QtWidgets.QDoubleSpinBox()
        self.spin_dem.setDecimals(2)
        self.spin_dem.setRange(0.1, 100.0)
        self.spin_dem.setSingleStep(0.5)
        self.spin_dem.setSuffix(" mm")
        self.spin_dem.setValue(self.settings.value(
            "dem_mm", reefshape_compact.COMPACT_DEM_RESOLUTION * 1000, type=float))
        dem_tail = QtWidgets.QLabel("to that resolution (the fine DEM is deleted)")
        self.check_unref = QtWidgets.QCheckBox(
            "Unreferenced files (left behind by interrupted or replaced builds)")
        outside = sum(b for _p, b, _d in summary.project_unreferenced)
        self.check_outside = QtWidgets.QCheckBox(
            "Unreferenced files outside any timepoint ({})".format(human(outside)))
        self.check_outside.setToolTip("\n".join(
            "{}  {}  {}".format(os.path.basename(p), human(b), d)
            for p, b, d in summary.project_unreferenced))
        self.check_outside.setVisible(bool(summary.project_unreferenced))

        grid.addWidget(self.check_keypoints, 0, 0, 1, 3)
        grid.addWidget(self.check_depth, 1, 0, 1, 3)
        grid.addWidget(self.check_ortho, 2, 0, 1, 3)
        grid.addWidget(self.check_dem, 3, 0)
        grid.addWidget(self.spin_dem, 3, 1)
        grid.addWidget(dem_tail, 3, 2)
        grid.addWidget(self.check_unref, 4, 0, 1, 3)
        grid.addWidget(self.check_outside, 5, 0, 1, 3)
        grid.setColumnStretch(2, 1)
        for check, key in ((self.check_keypoints, "keypoints"), (self.check_depth, "depth_maps"),
                           (self.check_ortho, "orthophotos"), (self.check_dem, "dems"),
                           (self.check_unref, "unreferenced")):
            check.setChecked(self.settings.value(key, True, type=bool))
            check.toggled.connect(lambda _on: self._refresh())
        self.check_outside.setChecked(self.settings.value("outside", False, type=bool))
        self.check_outside.toggled.connect(lambda _on: self._refresh())
        self.check_dem.toggled.connect(self.spin_dem.setEnabled)
        self.spin_dem.setEnabled(self.check_dem.isChecked())
        self.spin_dem.valueChanged.connect(lambda _v: self._fill_table())
        layout.addWidget(opts)

        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        buttons = QtWidgets.QDialogButtonBox()
        self.btn_compact = buttons.addButton("Compact", QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton("Close", QtWidgets.QDialogButtonBox.RejectRole)
        self.btn_compact.clicked.connect(self.compact)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._fill_table()
        self.table.itemChanged.connect(lambda _item: self._refresh())

    # -- table --

    def _threshold(self):
        return self.spin_dem.value() / 1000.0

    def _options(self):
        return dict(keypoints=self.check_keypoints.isChecked(),
                    depth_maps=self.check_depth.isChecked(),
                    orthophotos=self.check_ortho.isChecked(),
                    downsample=self.check_dem.isChecked(),
                    threshold=self._threshold(),
                    unreferenced=self.check_unref.isChecked())

    def _fill_table(self):
        checked = set(self._selected_keys()) if self.table.rowCount() else None
        threshold = self._threshold()
        chunks = list(self.doc.chunks)
        self.table.blockSignals(True)
        self.table.setRowCount(len(chunks))
        for row, chunk in enumerate(chunks):
            info = self.summary.chunks.get(chunk.key)
            name = QtWidgets.QTableWidgetItem(chunk.label)
            name.setData(QtCore.Qt.UserRole, chunk.key)
            name.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
            on = (chunk.key in checked) if checked is not None else True
            name.setCheckState(QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)
            self.table.setItem(row, self.COL_CHUNK, name)

            fine = info.fine_dems(threshold) if info else []
            other = [d for d in (info.dems if info else []) if d not in fine]
            labels = {c.key: c.label for c in chunks}
            dem_tip = "DEMs kept as they are: " + (", ".join(
                "{:.2f} mm".format(r * 1000) for _k, r, _b, _s in other) or "none")
            for _k, r, _b, shared in fine:
                if shared:
                    dem_tip += ("\nThe {:.2f} mm DEM's data is also used by {} (made by "
                                "duplicating this chunk), so it is only downsampled when "
                                "they are selected too.").format(
                                    r * 1000, ", ".join(labels.get(s, str(s)) for s in sorted(shared)))
            cells = {
                self.COL_KEYPOINTS: (human(info.keypoints) if info and info.keypoints else _NONE, ""),
                self.COL_DEPTH: (human(sum(b for _k, b in info.depth_maps)) if info and info.depth_maps else _NONE, ""),
                self.COL_ORTHO: (human(sum(b for _k, b in info.orthophotos)) if info and info.orthophotos else _NONE, ""),
                self.COL_DEM: (", ".join("{:.2f} mm ({}{})".format(
                                   r * 1000, human(b), ", shared" if shared else "")
                                   for _k, r, b, shared in fine) or _NONE, dem_tip),
                self.COL_UNREF: (human(sum(b for _p, b, _d in info.unreferenced)) if info and info.unreferenced else _NONE,
                                 "\n".join("{}  {}  {}".format(
                                     os.path.relpath(p, self.summary.index.files_dir), human(b), d)
                                     for p, b, d in (info.unreferenced if info else []))),
            }
            for col, (text, tip) in cells.items():
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(QtCore.Qt.ItemIsEnabled)
                item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                if tip:
                    item.setToolTip(tip)
                self.table.setItem(row, col, item)
            saves = QtWidgets.QTableWidgetItem("")
            saves.setFlags(QtCore.Qt.ItemIsEnabled)
            saves.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            self.table.setItem(row, self.COL_SAVES, saves)
        self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        self._refresh()

    def _selected_keys(self):
        keys = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_CHUNK)
            if item and item.checkState() == QtCore.Qt.Checked:
                keys.append(item.data(QtCore.Qt.UserRole))
        return keys

    def _set_all(self, checked):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_CHUNK)
            if item:
                item.setCheckState(QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)

    def _refresh(self):
        options = self._options()
        selected = set(self._selected_keys())
        total = 0
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            key = self.table.item(row, self.COL_CHUNK).data(QtCore.Qt.UserRole)
            info = self.summary.chunks.get(key)
            estimate = info.estimate(selected=selected, **options) if info else 0
            item = self.table.item(row, self.COL_SAVES)
            item.setText(("~" + human(estimate)) if estimate else _NONE)
            item.setForeground(QtGui.QBrush(QtGui.QColor(
                "#1a7f37" if (estimate and key in selected) else "#888888")))
            if key in selected:
                total += estimate
        self.table.blockSignals(False)
        if self.check_outside.isChecked():
            total += sum(b for _p, b, _d in self.summary.project_unreferenced)

        anything = any(self._options()[k] for k in
                       ("keypoints", "depth_maps", "orthophotos", "downsample", "unreferenced"))
        anything = anything or self.check_outside.isChecked()
        self.btn_compact.setEnabled(bool(selected) and anything)
        lines = ["Project size {}; compacting the selected timepoints saves about {}.".format(
            human(self.summary.total_bytes), human(total))]
        if getattr(self.doc, "modified", False):
            lines.append("The project has unsaved changes. It is saved before compacting, "
                         "so the sizes above (as of the last save) may change.")
        self.note.setText(" ".join(lines))

    def _save_settings(self):
        self.settings.setValue("keypoints", self.check_keypoints.isChecked())
        self.settings.setValue("depth_maps", self.check_depth.isChecked())
        self.settings.setValue("orthophotos", self.check_ortho.isChecked())
        self.settings.setValue("dems", self.check_dem.isChecked())
        self.settings.setValue("dem_mm", self.spin_dem.value())
        self.settings.setValue("unreferenced", self.check_unref.isChecked())
        self.settings.setValue("outside", self.check_outside.isChecked())

    # -- compacting --

    def compact(self):
        """Compact button. Any failure ends in a message, never a stuck dialog."""
        try:
            self._compact()
        except Exception as err:
            import traceback
            traceback.print_exc()
            Metashape.app.messageBox("Compact Project failed:\n\n{}".format(err))
        finally:
            self.setEnabled(True)

    def _compact(self):
        keys = self._selected_keys()
        if not keys:
            Metashape.app.messageBox("Select at least one timepoint.")
            return
        self._save_settings()
        options = self._options()
        labels = [c.label for c in self.doc.chunks if c.key in keys]
        parts = [name for name, on in (("key points", options["keypoints"]),
                                       ("depth maps", options["depth_maps"]),
                                       ("orthophotos", options["orthophotos"]),
                                       ("DEMs finer than {:g} mm (replaced with {:g} mm copies)".format(
                                           self.spin_dem.value(), self.spin_dem.value()), options["downsample"]),
                                       ("unreferenced files", options["unreferenced"])) if on]
        if self.check_outside.isChecked():
            parts.append("unreferenced files outside any timepoint")
        reply = QtWidgets.QMessageBox.question(
            self, "Compact project?",
            "Remove {} from {} timepoint(s) ({}) and save the project?\n\n"
            "This cannot be undone. Anything another timepoint still uses is "
            "kept.".format(", ".join(parts), len(keys), ", ".join(labels)),
            QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel,
            QtWidgets.QMessageBox.Cancel)
        if reply != QtWidgets.QMessageBox.Ok:
            return

        self.setEnabled(False)
        progress = QtWidgets.QProgressDialog("Starting...", "Cancel", 0, 100, self)
        progress.setWindowTitle("Compacting project")
        progress.setWindowModality(QtCore.Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.show()
        QtWidgets.QApplication.processEvents()
        reporter = ProgressDialogReporter(progress, "Step {index} of {total}\n{name}")
        try:
            result = reefshape_compact.compact_project(
                self.doc, keys,
                keypoints=options["keypoints"], depth_maps=options["depth_maps"],
                orthophotos=options["orthophotos"], downsample_dems=options["downsample"],
                dem_resolution=options["threshold"], unreferenced=options["unreferenced"],
                project_unreferenced=self.check_outside.isChecked(), reporter=reporter)
        except reefshape_core.WorkflowError as err:
            reporter.stop()
            progress.close()
            Metashape.app.messageBox(str(err))
            return
        except Exception as err:
            reporter.stop()
            progress.close()
            if isinstance(err, ProgressCancelled) or reporter.cancelled:
                Metashape.app.messageBox(
                    "Compacting was cancelled before the project was saved.\n\n"
                    "Steps already done are only in the open project: reopen it "
                    "without saving to discard them, or save to keep them.")
                return
            raise
        reporter.stop()
        progress.close()

        message = "Freed {} ({} -> {}).".format(
            human(result.freed), human(result.size_before), human(result.size_after))
        if result.removed:
            message += "\n\nRemoved:\n" + "\n".join("- " + r for r in result.removed)
        if result.deleted:
            message += "\n\nDeleted {} unreferenced folder(s), {}.".format(
                len(result.deleted), human(sum(b for _p, b, _d in result.deleted)))
        if result.warnings:
            message += "\n\nNote:\n" + "\n\n".join("- " + w for w in result.warnings)
        print(message)
        Metashape.app.messageBox(message)
        self.accept()

    def reject(self):
        self._save_settings()
        super().reject()


def run_compact_project():
    doc = Metashape.app.document
    try:
        reefshape_compact.check_document(doc)
    except reefshape_core.WorkflowError as err:
        Metashape.app.messageBox(str(err))
        return
    if not doc.chunks:
        Metashape.app.messageBox("This project has no chunks.")
        return
    QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
    try:
        summary = reefshape_compact.summarise(doc)
    except project_files.ManifestError as err:
        Metashape.app.messageBox(
            "Could not read this project's files, so it cannot be compacted:\n\n{}".format(err))
        return
    except Exception as err:
        Metashape.app.messageBox("Compact Project error:\n\n{}".format(err))
        return
    finally:
        QtWidgets.QApplication.restoreOverrideCursor()
    try:
        dlg = CompactProjectDlg(QtWidgets.QApplication.instance().activeWindow(), summary)
        dlg.exec()
    except Exception as err:
        Metashape.app.messageBox("Compact Project error:\n\n{}".format(err))


label = "ReefShape/Tools/Compact Project"
Metashape.app.removeMenuItem(label)
Metashape.app.addMenuItem(label, run_compact_project)
print("To execute this script press {}".format(label))
