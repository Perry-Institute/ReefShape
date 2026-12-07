"""
Export Multitemporal Data
Will Greene, Perry Institute for Marine Science

Exports several timepoints (chunks) of a plot together: the same products as
the full workflow's export step -- processing report, GIS orthomosaic, DEM and
boundary shapefile, TagLab outputs and legacy TagLab outputs -- plus a single
TagLab project that holds every selected timepoint, in date order.

What makes it multitemporal rather than just "export each chunk" is the grid.
Metashape starts an exported raster exactly at the corner of the area being
exported, so chunks exported one at a time, each over its own extent, land a
fraction of a pixel apart. Here every chunk is exported at one resolution over
one shared extent, so the timepoints share every pixel boundary and line up
pixel for pixel in TagLab and in GIS.

The processing itself is reefshape_core.export_multitemporal; this file is only
the dialog.
"""

import os

import Metashape
from PySide2 import QtCore, QtWidgets

from reefshape_modules import reefshape_core
from reefshape_modules.qt_progress import ProgressCancelled, ProgressDialogReporter


class ExportMultitemporalDlg(QtWidgets.QDialog):

    COL_CHUNK, COL_ORTHO, COL_DEM, COL_BOUNDARY = range(4)

    def __init__(self, parent):
        QtWidgets.QDialog.__init__(self, parent)
        self.setWindowTitle("Export Multitemporal Data")
        self.setMinimumWidth(640)
        self.doc = Metashape.app.document
        self.settings = QtCore.QSettings("ReefShape", "ExportMultitemporal")

        layout = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel(
            "Exports the selected timepoints on one shared pixel grid, so they "
            "line up pixel for pixel, and writes one TagLab project holding "
            "all of them.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # ---- Timepoints ----
        chunks_box = QtWidgets.QGroupBox("Timepoints to export")
        chunks_layout = QtWidgets.QVBoxLayout(chunks_box)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["Chunk", "Orthomosaic", "DEM", "Boundary"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_CHUNK, QtWidgets.QHeaderView.Stretch)
        for col in (self.COL_ORTHO, self.COL_DEM, self.COL_BOUNDARY):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeToContents)
        chunks_layout.addWidget(self.table)

        row = QtWidgets.QHBoxLayout()
        select_all = QtWidgets.QPushButton("Select all")
        select_all.clicked.connect(lambda: self._set_all(True))
        select_none = QtWidgets.QPushButton("Select none")
        select_none.clicked.connect(lambda: self._set_all(False))
        row.addWidget(select_all)
        row.addWidget(select_none)
        row.addStretch(1)
        chunks_layout.addLayout(row)

        self.boundary_note = QtWidgets.QLabel("")
        self.boundary_note.setWordWrap(True)
        chunks_layout.addWidget(self.boundary_note)
        layout.addWidget(chunks_box)

        # ---- Resolution ----
        res_box = QtWidgets.QGroupBox("Resolution")
        res_layout = QtWidgets.QGridLayout(res_box)
        self.spin_ortho = self._resolution_spin(
            "ortho_resolution", reefshape_core.MULTITEMPORAL_ORTHO_RESOLUTION)
        self.spin_dem = self._resolution_spin(
            "dem_resolution", reefshape_core.MULTITEMPORAL_DEM_RESOLUTION)
        res_layout.addWidget(QtWidgets.QLabel("Orthomosaic (m):"), 0, 0)
        res_layout.addWidget(self.spin_ortho, 0, 1)
        res_layout.addWidget(QtWidgets.QLabel("DEM (m):"), 0, 2)
        res_layout.addWidget(self.spin_dem, 0, 3)
        res_note = QtWidgets.QLabel(
            "Every timepoint is written at these resolutions. Rasters stored "
            "at a different resolution are resampled.")
        res_note.setWordWrap(True)
        res_note.setStyleSheet("color: palette(mid);")
        res_layout.addWidget(res_note, 1, 0, 1, 4)
        layout.addWidget(res_box)

        # ---- Outputs ----
        out_box = QtWidgets.QGroupBox("Outputs")
        out_layout = QtWidgets.QVBoxLayout(out_box)
        folder_row = QtWidgets.QHBoxLayout()
        folder_row.addWidget(QtWidgets.QLabel("Folder:"))
        self.edit_folder = QtWidgets.QLineEdit(
            os.path.dirname(self.doc.path) if self.doc.path else "")
        self.edit_folder.setPlaceholderText("Choose a folder for the outputs")
        folder_row.addWidget(self.edit_folder, 1)
        browse = QtWidgets.QPushButton("Browse...")
        browse.clicked.connect(self._choose_folder)
        folder_row.addWidget(browse)
        out_layout.addLayout(folder_row)

        self.check_report = QtWidgets.QCheckBox("Processing report (PDF) for each timepoint")
        self.check_gis = QtWidgets.QCheckBox("GIS outputs (orthomosaic, DEM, boundary shapefile)")
        self.check_taglab = QtWidgets.QCheckBox("TagLab outputs, with one TagLab project holding every timepoint")
        self.check_legacy = QtWidgets.QCheckBox("TagLab outputs (legacy, for unmodified TagLab)")
        self.check_taglab.setToolTip(
            "Single JPEG-compressed files clipped to the plot boundary, for the "
            "TagLab version that accepts large images, plus a TagLab project "
            "(<project>_multitemporal.json) with the timepoints in date order.")
        self.check_legacy.setToolTip(
            "LZW-compressed, split into blocks of at most 32767 px, with the DEM "
            "at the orthomosaic's resolution. Written to taglab_outputs_legacy. "
            "No project file.")
        for box, key, default in ((self.check_report, "report", False),
                                  (self.check_gis, "gis", True),
                                  (self.check_taglab, "taglab", True),
                                  (self.check_legacy, "taglab_legacy", False)):
            box.setChecked(self.settings.value(key, default, type=bool))
            box.toggled.connect(lambda _on: self._refresh_note())
            out_layout.addWidget(box)
        layout.addWidget(out_box)

        # ---- Buttons ----
        buttons = QtWidgets.QDialogButtonBox()
        self.btn_export = buttons.addButton("Export", QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton("Close", QtWidgets.QDialogButtonBox.RejectRole)
        self.btn_export.clicked.connect(self.export)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._fill_table()
        self.table.itemChanged.connect(lambda _item: self._refresh_note())
        self._refresh_note()

    # -- construction helpers --

    def _resolution_spin(self, key, default):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setDecimals(5)
        spin.setRange(0.00001, 10.0)
        spin.setSingleStep(0.0005)
        spin.setValue(self.settings.value(key, default, type=float))
        return spin

    def _fill_table(self):
        chunks = list(self.doc.chunks)
        self.table.blockSignals(True)
        self.table.setRowCount(len(chunks))
        for row, chunk in enumerate(chunks):
            ortho, dem = chunk.orthomosaic, chunk.elevation
            boundary = reefshape_core.find_outer_boundary(chunk) is not None
            usable = ortho is not None and dem is not None

            name = QtWidgets.QTableWidgetItem(chunk.label)
            name.setData(QtCore.Qt.UserRole, chunk.key)
            if usable:
                name.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
                name.setCheckState(QtCore.Qt.Checked)
            else:
                name.setFlags(QtCore.Qt.NoItemFlags)
                name.setCheckState(QtCore.Qt.Unchecked)
                name.setToolTip("Needs both an orthomosaic and a DEM to be exported.")
            self.table.setItem(row, self.COL_CHUNK, name)

            def cell(col, value, tip=""):
                item = QtWidgets.QTableWidgetItem(value)
                item.setFlags(QtCore.Qt.ItemIsEnabled if usable else QtCore.Qt.NoItemFlags)
                if tip:
                    item.setToolTip(tip)
                self.table.setItem(row, col, item)

            cell(self.COL_ORTHO, "{:.2f} mm".format(ortho.resolution * 1000) if ortho else "none")
            cell(self.COL_DEM, "{:.2f} mm".format(dem.resolution * 1000) if dem else "none")
            cell(self.COL_BOUNDARY, "yes" if boundary else "none",
                 "" if boundary else "No TagLab outputs for this timepoint without a boundary.")
        self.table.blockSignals(False)
        self.table.resizeRowsToContents()

    # -- state --

    def _selected_chunks(self):
        by_key = {chunk.key: chunk for chunk in self.doc.chunks}
        chosen = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_CHUNK)
            if item and item.checkState() == QtCore.Qt.Checked:
                chunk = by_key.get(item.data(QtCore.Qt.UserRole))
                if chunk is not None:
                    chosen.append(chunk)
        return chosen

    def _set_all(self, checked):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_CHUNK)
            if item and item.flags() & QtCore.Qt.ItemIsUserCheckable:
                item.setCheckState(QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)

    def _boundary_problems(self, chunks):
        """(chunks without a boundary, chunks whose boundary differs)."""
        missing = [c.label for c in chunks
                   if reefshape_core.find_outer_boundary(c) is None]
        different = []
        if chunks:
            try:
                different = reefshape_core.mismatched_boundaries(chunks, chunks[0].crs)
            except Exception:
                different = []
        return missing, different

    def _refresh_note(self):
        chunks = self._selected_chunks()
        self.btn_export.setEnabled(bool(chunks))
        if not (self.check_taglab.isChecked() or self.check_legacy.isChecked()):
            self.boundary_note.setText("")
            return
        missing, different = self._boundary_problems(chunks)
        if not chunks:
            text, colour = "Select at least one timepoint.", "palette(mid)"
        elif missing or different:
            parts = []
            if missing:
                parts.append("No boundary, so no TagLab outputs: {}.".format(", ".join(missing)))
            if different:
                parts.append("Boundary differs from {}'s, so the TagLab maps will "
                             "not cover the same ground: {}.".format(
                                 chunks[0].label, ", ".join(different)))
            parts.append("Use Tools > Copy Boundary to give every timepoint the same boundary.")
            text, colour = " ".join(parts), "#b8860b"
        elif len(chunks) > 1:
            text, colour = ("All {} timepoints share the same boundary.".format(len(chunks)),
                            "#1a7f37")
        else:
            text, colour = "", "palette(mid)"
        self.boundary_note.setText(text)
        self.boundary_note.setStyleSheet("color: {};".format(colour))

    def _choose_folder(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Folder for the outputs", self.edit_folder.text())
        if folder:
            self.edit_folder.setText(folder)

    def _save_settings(self):
        self.settings.setValue("ortho_resolution", self.spin_ortho.value())
        self.settings.setValue("dem_resolution", self.spin_dem.value())
        self.settings.setValue("report", self.check_report.isChecked())
        self.settings.setValue("gis", self.check_gis.isChecked())
        self.settings.setValue("taglab", self.check_taglab.isChecked())
        self.settings.setValue("taglab_legacy", self.check_legacy.isChecked())

    # -- export --

    def export(self):
        """Export button. Any failure ends in a message, never a stuck dialog."""
        try:
            self._export()
        except Exception as err:
            import traceback
            traceback.print_exc()
            Metashape.app.messageBox("Export failed:\n\n{}".format(err))
        finally:
            self.setEnabled(True)

    def _export(self):
        chunks = self._selected_chunks()
        folder = self.edit_folder.text().strip()
        options = dict(export_report=self.check_report.isChecked(),
                       export_gis=self.check_gis.isChecked(),
                       export_taglab=self.check_taglab.isChecked(),
                       export_taglab_legacy=self.check_legacy.isChecked())
        if not chunks:
            Metashape.app.messageBox("Select at least one timepoint to export.")
            return
        if not any(options.values()):
            Metashape.app.messageBox("Select at least one kind of output.")
            return
        if not folder:
            Metashape.app.messageBox("Choose a folder for the outputs.")
            return
        self._save_settings()

        if options["export_taglab"] or options["export_taglab_legacy"]:
            missing, different = self._boundary_problems(chunks)
            if different:
                reply = QtWidgets.QMessageBox.question(
                    self, "Boundaries differ",
                    "The plot boundary of {} differs from {}'s, so their TagLab "
                    "maps will not cover the same ground.\n\nUse Tools > Copy "
                    "Boundary to give every timepoint the same boundary, or "
                    "continue anyway?".format(", ".join(different), chunks[0].label),
                    QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel,
                    QtWidgets.QMessageBox.Cancel)
                if reply != QtWidgets.QMessageBox.Ok:
                    return

        project_name = os.path.splitext(os.path.basename(self.doc.path or ""))[0] or "project"
        existing = [p for p in reefshape_core.multitemporal_targets(
            chunks, folder, project_name, **options) if os.path.exists(p)]
        if existing:
            reply = QtWidgets.QMessageBox.question(
                self, "Replace existing files?",
                "{} file(s) from an earlier export will be replaced, for "
                "example:\n\n{}\n\nContinue?".format(
                    len(existing), os.path.basename(existing[0])),
                QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel,
                QtWidgets.QMessageBox.Ok)
            if reply != QtWidgets.QMessageBox.Ok:
                return

        self.setEnabled(False)
        progress = QtWidgets.QProgressDialog("Starting...", "Cancel", 0, 100, self)
        progress.setWindowTitle("Exporting timepoints")
        progress.setWindowModality(QtCore.Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.show()
        QtWidgets.QApplication.processEvents()

        reporter = ProgressDialogReporter(progress, "Timepoint {index} of {total}\n{name}")
        try:
            result = reefshape_core.export_multitemporal(
                self.doc, chunks, folder,
                ortho_resolution=self.spin_ortho.value(),
                dem_resolution=self.spin_dem.value(),
                project_name=project_name,
                reporter=reporter, **options)
        except reefshape_core.WorkflowError as err:
            reporter.stop()
            progress.close()
            Metashape.app.messageBox(str(err))
            return
        except Exception as err:
            reporter.stop()
            progress.close()
            # Metashape wraps an exception raised in its progress callback in
            # its own, so recognise a cancel by the dialog as well as the type.
            if isinstance(err, ProgressCancelled) or progress.wasCanceled():
                Metashape.app.messageBox(
                    "Export cancelled. Files that were already finished are "
                    "kept; the one in progress was not written.")
                return
            raise
        reporter.stop()
        progress.close()

        taglab = [p for p in result.outputs if p.endswith(".json")]
        message = "Exported {} timepoint(s) to:\n{}".format(len(chunks), folder)
        if taglab:
            message += "\n\nTagLab project:\n{}".format(taglab[0])
        if result.warnings:
            message += "\n\nNote:\n" + "\n\n".join("- " + w for w in result.warnings)
        print(message)
        Metashape.app.messageBox(message)
        self.accept()

    def reject(self):
        self._save_settings()
        super().reject()


def run_script():
    app = QtWidgets.QApplication.instance()
    parent = app.activeWindow()
    doc = Metashape.app.document
    if not doc or not doc.chunks:
        Metashape.app.messageBox("This project has no chunks to export.")
        return
    try:
        dlg = ExportMultitemporalDlg(parent)
        dlg.exec()
    except Exception as err:
        Metashape.app.messageBox("Export Multitemporal Data error:\n\n{}".format(err))


label = "ReefShape/Tools/Export Multitemporal Data"
Metashape.app.removeMenuItem(label)
Metashape.app.addMenuItem(label, run_script)
print("To execute this script press {}".format(label))
