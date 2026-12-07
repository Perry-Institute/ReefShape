"""
Copy Boundary
Will Greene, Perry Institute for Marine Science

Copies the outer boundary polygon from one timepoint (chunk) to any number of
others in one go, so every timepoint in a time series clips its exports to
exactly the same ground and the maps line up pixel for pixel (for TagLab and
Export Multitemporal Data).

Pick the source timepoint, tick the timepoints to copy to, and press Copy.
Outer boundaries already in a target timepoint are not deleted: they are set
to boundary type "None", which keeps the polygon but stops it acting as a
boundary, so the copied boundary is the only outer boundary in that chunk.
Running the tool again does not pile up copies: a target that already holds
the same polygon has that one switched back on instead of getting another.

The copying itself is copy_boundary(); the rest of this file is the dialog.
"""

import Metashape
from PySide2 import QtCore, QtGui, QtWidgets

OUTER = Metashape.Shape.BoundaryType.OuterBoundary
NO_BOUNDARY = Metashape.Shape.BoundaryType.NoBoundary
POLYGON = Metashape.Geometry.Type.PolygonType

COPIED_LABEL = "Copied Boundary"

# Vertices this close (in x and y) count as the same point when deciding
# whether a target already holds the boundary. About a millimetre either way.
SAME_POINT_M = 1e-3
SAME_POINT_DEG = 1e-8


class CopyError(Exception):
    """The boundary cannot be copied to this chunk."""


# ---------------------------------------------------------------------------
# Copying (no user interface, so it can be tested on its own)
# ---------------------------------------------------------------------------

def outer_boundaries(chunk):
    """Every shape in the chunk that is set as an outer boundary."""
    if not chunk.shapes:
        return []
    return [shape for shape in chunk.shapes if shape.boundary_type == OUTER]


def _is_geographic(crs):
    wkt = crs.wkt if crs is not None else ""
    return "GEOGCS" in wkt and "PROJCS" not in wkt and "LOCAL_CS" not in wkt


def _same_crs(a, b):
    return a is None or b is None or a.wkt == b.wkt


def _vertices(coordinates):
    """All vertices of a geometry's (possibly nested) coordinate lists."""
    for item in coordinates:
        if isinstance(item, Metashape.Vector):
            yield item
        else:
            yield from _vertices(item)


def _ring(points):
    """A ring as a list of Vectors, without the closing repeat of the first."""
    points = [Metashape.Vector(list(p)) for p in points]
    if len(points) > 1 and tuple(points[0]) == tuple(points[-1]):
        points = points[:-1]
    return points


def _geometry_in(geometry, source_crs, target_crs):
    """The source geometry expressed in the target's shape coordinate system."""
    if _same_crs(source_crs, target_crs):
        return geometry
    if geometry.type != POLYGON:
        raise CopyError(
            "its shapes use a different coordinate system ({}) and the boundary "
            "is not a simple polygon, so it cannot be converted".format(target_crs.name))
    try:
        rings = [[Metashape.CoordinateSystem.transform(v, source_crs, target_crs)
                  for v in _ring(ring)] for ring in geometry.coordinates]
    except Exception as err:
        print("Copy Boundary: {} -> {}: {}".format(source_crs.name, target_crs.name, err))
        raise CopyError(
            "its shapes are in {} and the boundary is in {}, which cannot be "
            "converted to it".format(target_crs.name, source_crs.name))
    if len(rings) > 1:
        return Metashape.Geometry.Polygon(rings[0], rings[1:])
    return Metashape.Geometry.Polygon(rings[0])


def _same_geometry(a, b, tolerance):
    """True when two geometries have the same vertices in plan view. Heights
    are ignored: they are irrelevant to clipping and change when a polygon is
    draped on a DEM."""
    if not a or not b or a.type != b.type:
        return False
    va, vb = list(_vertices(a.coordinates)), list(_vertices(b.coordinates))
    return len(va) == len(vb) and all(
        abs(p.x - q.x) <= tolerance and abs(p.y - q.y) <= tolerance
        for p, q in zip(va, vb))


def _tolerance(crs):
    return SAME_POINT_DEG if _is_geographic(crs) else SAME_POINT_M


def _matching_shape(chunk, geometry, crs):
    """A shape in the chunk that already holds this geometry, preferring one
    that is still the outer boundary. Inner boundaries are never reused."""
    if not chunk.shapes:
        return None
    tolerance = _tolerance(crs)
    matches = [shape for shape in chunk.shapes
               if shape.boundary_type in (OUTER, NO_BOUNDARY)
               and _same_geometry(shape.geometry, geometry, tolerance)]
    active = [shape for shape in matches if shape.boundary_type == OUTER]
    return (active or matches or [None])[0]


def target_status(source_chunk, target_chunk):
    """What copying would do to the target, for the dialog:
    ("none" | "other" | "same" | "error", text)."""
    source = outer_boundaries(source_chunk)
    if not source:
        return "error", "the source has no boundary"
    current = outer_boundaries(target_chunk)
    try:
        crs = target_chunk.shapes.crs if target_chunk.shapes else source_chunk.shapes.crs
        geometry = _geometry_in(source[0].geometry, source_chunk.shapes.crs, crs)
    except CopyError as err:
        return "error", "cannot copy: " + str(err)
    match = _matching_shape(target_chunk, geometry, crs)
    if match is not None and match.boundary_type == OUTER and len(current) == 1:
        return "same", "already has this boundary"
    if not current:
        return "none", "no outer boundary"
    names = ", ".join("'{}'".format(s.label or "unnamed") for s in current)
    if match is not None and match.boundary_type == OUTER:
        return "other", "has this boundary and {} more; the others will be set to None".format(
            len(current) - 1)
    return "other", "{} will be set to None".format(names)


class CopyOutcome:
    """What copy_boundary did to one target chunk."""

    def __init__(self, chunk_label):
        self.chunk_label = chunk_label
        self.action = None         # "copied", "reactivated" or "unchanged"
        self.deactivated = []      # labels of outer boundaries set to None

    def describe(self):
        text = {"copied": "copied",
                "reactivated": "switched its earlier copy back on",
                "unchanged": "already had this boundary"}[self.action]
        if self.deactivated:
            text += "; set {} to None".format(
                ", ".join("'{}'".format(name) for name in self.deactivated))
        return "{}: {}".format(self.chunk_label, text)


def copy_boundary(source_chunk, target_chunk, label=None):
    """Make the source chunk's outer boundary the only outer boundary of the
    target chunk. Returns a CopyOutcome; raises CopyError if it cannot.

    Existing outer boundaries in the target are set to NoBoundary rather than
    deleted. If the target already holds the same polygon (from an earlier
    copy, or because it was duplicated from the source) that shape is used
    instead of adding another.
    """
    if source_chunk.key == target_chunk.key:
        raise CopyError("it is the source")
    sources = outer_boundaries(source_chunk)
    if not sources:
        raise CopyError("'{}' has no outer boundary to copy".format(source_chunk.label))
    source = sources[0]
    source_crs = source_chunk.shapes.crs

    target_crs = target_chunk.shapes.crs if target_chunk.shapes else source_crs
    geometry = _geometry_in(source.geometry, source_crs, target_crs)

    if not target_chunk.shapes:
        target_chunk.shapes = Metashape.Shapes()
        target_chunk.shapes.crs = source_crs

    outcome = CopyOutcome(target_chunk.label)
    match = _matching_shape(target_chunk, geometry, target_crs)
    keep = match.key if match is not None else None
    for shape in target_chunk.shapes:
        if shape.boundary_type == OUTER and shape.key != keep:
            shape.boundary_type = NO_BOUNDARY
            outcome.deactivated.append(shape.label or "unnamed")

    if match is not None:
        outcome.action = "unchanged" if match.boundary_type == OUTER else "reactivated"
        match.boundary_type = OUTER
        return outcome

    shape = target_chunk.shapes.addShape()
    shape.label = label or "{} (from {})".format(COPIED_LABEL, source_chunk.label)
    shape.boundary_type = OUTER
    shape.geometry = geometry
    outcome.action = "copied"
    return outcome


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------

class CopyBoundaryDlg(QtWidgets.QDialog):

    COL_CHUNK, COL_STATUS = range(2)

    def __init__(self, parent, doc):
        QtWidgets.QDialog.__init__(self, parent)
        self.setWindowTitle("Copy Boundary")
        self.setMinimumWidth(560)
        self.doc = doc
        self._ticked = {}   # chunk key -> ticked, kept across source changes

        layout = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel(
            "Copies the outer boundary from one timepoint to the others you tick, "
            "so their exports cover exactly the same ground. Outer boundaries "
            "already in those timepoints are kept but set to boundary type "
            "\"None\", leaving the copied one as their only outer boundary.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QtWidgets.QFormLayout()
        self.source_combo = QtWidgets.QComboBox()
        form.addRow("Copy from:", self.source_combo)
        layout.addLayout(form)
        self.source_note = QtWidgets.QLabel("")
        self.source_note.setWordWrap(True)
        self.source_note.setStyleSheet("color: #666666;")
        layout.addWidget(self.source_note)

        box = QtWidgets.QGroupBox("Copy to")
        box_layout = QtWidgets.QVBoxLayout(box)
        self.table = QtWidgets.QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Timepoint", "Outer boundary now"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_CHUNK, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self.COL_STATUS, QtWidgets.QHeaderView.Stretch)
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

        buttons = QtWidgets.QDialogButtonBox()
        self.btn_copy = buttons.addButton("Copy Boundary", QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton("Close", QtWidgets.QDialogButtonBox.RejectRole)
        self.btn_copy.clicked.connect(self.copy)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # Every chunk is listed so the order matches the Workspace; the ones
        # without a boundary are shown but cannot be picked.
        chunks = list(doc.chunks)
        model = self.source_combo.model()
        default = None
        active = doc.chunk.key if doc.chunk is not None else None
        for index, chunk in enumerate(chunks):
            has = bool(outer_boundaries(chunk))
            self.source_combo.addItem(chunk.label if has else chunk.label + "  (no boundary)",
                                      chunk.key)
            if not has:
                model.item(index).setEnabled(False)
            elif default is None or chunk.key == active:
                default = index   # the active chunk if it has one, else the first
        self.source_combo.setCurrentIndex(default if default is not None else 0)
        self.source_combo.currentIndexChanged.connect(lambda _i: self._fill_table())
        self.table.itemChanged.connect(self._item_changed)
        self._fill_table()

    def _chunk(self, key):
        return next((c for c in self.doc.chunks if c.key == key), None)

    def source(self):
        return self._chunk(self.source_combo.currentData())

    def _fill_table(self):
        source = self.source()
        boundaries = outer_boundaries(source) if source is not None else []
        if not boundaries:
            self.source_note.setText("This timepoint has no outer boundary.")
        else:
            first = boundaries[0]
            vertices = len(list(_vertices(first.geometry.coordinates)))
            note = "Boundary '{}', {} vertices.".format(first.label or "unnamed", vertices)
            if len(boundaries) > 1:
                note += (" This timepoint has {} outer boundaries; only the first is "
                         "copied.".format(len(boundaries)))
            self.source_note.setText(note)

        targets = [c for c in self.doc.chunks if source is None or c.key != source.key]
        self.table.blockSignals(True)
        self.table.setRowCount(len(targets))
        for row, chunk in enumerate(targets):
            state, text = target_status(source, chunk) if source is not None else ("error", "")
            name = QtWidgets.QTableWidgetItem(chunk.label)
            name.setData(QtCore.Qt.UserRole, chunk.key)
            if state == "error":
                name.setFlags(QtCore.Qt.ItemIsUserCheckable)   # shown, but cannot be ticked
                ticked = False
            else:
                name.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
                ticked = self._ticked.get(chunk.key, state != "same")
            name.setCheckState(QtCore.Qt.Checked if ticked else QtCore.Qt.Unchecked)
            self.table.setItem(row, self.COL_CHUNK, name)
            status = QtWidgets.QTableWidgetItem(text)
            status.setFlags(QtCore.Qt.ItemIsEnabled)
            status.setToolTip(text)
            colour = {"error": "#b42318", "same": "#888888"}.get(state)
            if colour:
                status.setForeground(QtGui.QBrush(QtGui.QColor(colour)))
            self.table.setItem(row, self.COL_STATUS, status)
        self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        self._refresh()

    def _item_changed(self, item):
        if item.column() == self.COL_CHUNK:
            self._ticked[item.data(QtCore.Qt.UserRole)] = item.checkState() == QtCore.Qt.Checked
        self._refresh()

    def selected_keys(self):
        keys = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_CHUNK)
            if (item and item.flags() & QtCore.Qt.ItemIsEnabled
                    and item.checkState() == QtCore.Qt.Checked):
                keys.append(item.data(QtCore.Qt.UserRole))
        return keys

    def _set_all(self, checked):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_CHUNK)
            if item and item.flags() & QtCore.Qt.ItemIsEnabled:
                item.setCheckState(QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)

    def _refresh(self):
        source = self.source()
        self.btn_copy.setEnabled(bool(source is not None and outer_boundaries(source)
                                      and self.selected_keys()))

    def copy(self):
        """Copy button. Failures are shown in a message box: one escaping a Qt
        slot only reaches the console, which most users never see."""
        try:
            self._copy()
        except Exception as err:
            import traceback
            traceback.print_exc()
            Metashape.app.messageBox("Could not copy the boundary:\n\n{}".format(err))

    def _copy(self):
        source = self.source()
        keys = self.selected_keys()
        if source is None or not keys:
            Metashape.app.messageBox("Choose a source timepoint and at least one to copy to.")
            return
        done, failed = [], []
        for key in keys:
            target = self._chunk(key)
            if target is None:
                continue
            try:
                done.append(copy_boundary(source, target))
            except CopyError as err:
                failed.append("{}: {}".format(target.label, err))
        Metashape.app.update()

        changed = [o for o in done if o.action != "unchanged" or o.deactivated]
        lines = ["Copied the outer boundary from '{}'.".format(source.label)]
        if done:
            lines.append("\n".join("- " + o.describe() for o in done))
        if failed:
            lines.append("Not copied:\n" + "\n".join("- " + f for f in failed))
        if changed:
            lines.append("Save the project to keep the changes.")
        message = "\n\n".join(lines)
        print(message)
        Metashape.app.messageBox(message)
        if not failed:
            self.accept()
        else:
            self._fill_table()


def show_boundary_copy_tool():
    doc = Metashape.app.document
    try:
        if len(doc.chunks) < 2:
            Metashape.app.messageBox(
                "Copying a boundary needs at least two chunks: one that has the "
                "boundary and one to copy it to.")
            return
        if not any(outer_boundaries(chunk) for chunk in doc.chunks):
            Metashape.app.messageBox(
                "No chunk in this project has an outer boundary to copy. Create one "
                "first (Tools > Create Boundary from Markers or from Photos, or draw "
                "a polygon and set its boundary type to Outer).")
            return
        dlg = CopyBoundaryDlg(QtWidgets.QApplication.instance().activeWindow(), doc)
        dlg.exec_()
    except Exception as err:
        import traceback
        traceback.print_exc()
        Metashape.app.messageBox("Copy Boundary error:\n\n{}".format(err))


def add_custom_menu():
    Metashape.app.removeMenuItem("ReefShape/Tools/Copy Boundary Polygon")
    Metashape.app.removeMenuItem("ReefShape/Tools/Copy Boundary")
    Metashape.app.addMenuItem("ReefShape/Tools/Copy Boundary", show_boundary_copy_tool)


def main():
    add_custom_menu()


if __name__ == "__main__":
    main()
