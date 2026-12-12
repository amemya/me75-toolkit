"""Parser and physical value decoder for TunerPro v1.50 XDF files (Bosch ME7.5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import struct
from typing import Dict, List, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET


@dataclass
class MathConv:
    equation: str
    scale: float = 1.0
    offset: float = 0.0
    is_linear: bool = True

    @classmethod
    def from_equation(cls, eq: str) -> "MathConv":
        eq_clean = eq.strip()
        if eq_clean == "X" or not eq_clean:
            return cls(equation=eq_clean or "X", scale=1.0, offset=0.0, is_linear=True)
        # Match common mesim format: "A * X" or "A * X+ B" or "A * X + B"
        m = re.fullmatch(
            r"([+-]?\d+(?:\.\d+)?)\s*\*\s*X(?:\s*\+\s*([+-]?\d+(?:\.\d+)?))?",
            eq_clean,
        )
        if m:
            scale = float(m.group(1))
            offset = float(m.group(2)) if m.group(2) is not None else 0.0
            return cls(equation=eq_clean, scale=scale, offset=offset, is_linear=True)
        return cls(equation=eq_clean, is_linear=False)

    def eval(self, raw: float) -> float:
        if self.is_linear:
            return self.scale * raw + self.offset
        return float(eval(self.equation, {"__builtins__": {}}, {"X": raw}))


@dataclass
class XdfAxis:
    axis_id: str  # 'x', 'y', or 'z'
    address: Optional[int]
    element_bits: int
    count: int
    row_count: int
    col_count: int
    type_flags: int
    stride_bits: int
    units: str
    decimal_places: int
    math: MathConv
    labels: List[str] = field(default_factory=list)
    is_embedded_link: bool = False

    @property
    def is_signed(self) -> bool:
        return bool(self.type_flags & 0x01)

    @property
    def is_lsb_first(self) -> bool:
        # In ME7.5 mesim XDF, DEFAULTS has lsbfirst="1"; 16-bit elements explicitly set 0x02,
        # 8-bit elements are endian-neutral. Bit 0x02 indicates LSB-first when 16/32-bit.
        if self.element_bits <= 8:
            return True
        return bool(self.type_flags & 0x02)

    @property
    def element_bytes(self) -> int:
        return self.element_bits // 8

    @property
    def byte_size(self) -> int:
        if self.axis_id == "z":
            return self.row_count * self.col_count * self.element_bytes
        return self.count * self.element_bytes


@dataclass
class XdfItem:
    kind: str  # 'CONSTANT' or 'TABLE'
    title: str
    description: str
    categories: List[str]
    hn_address: int
    element_bits: int
    type_flags: int
    units: str
    decimal_places: int
    math: MathConv
    row_count: int = 1
    col_count: int = 1
    x_axis: Optional[XdfAxis] = None
    y_axis: Optional[XdfAxis] = None
    z_axis: Optional[XdfAxis] = None
    # Populated after alignment to target ROM (HJ/EN)
    aligned_address: Optional[int] = None
    aligned_x_address: Optional[int] = None
    aligned_y_address: Optional[int] = None
    alignment_delta: Optional[int] = None
    alignment_confidence: str = "unaligned"

    @property
    def is_signed(self) -> bool:
        return bool(self.type_flags & 0x01)

    @property
    def is_lsb_first(self) -> bool:
        if self.element_bits <= 8:
            return True
        return bool(self.type_flags & 0x02)

    @property
    def element_bytes(self) -> int:
        return self.element_bits // 8

    @property
    def byte_size(self) -> int:
        return self.row_count * self.col_count * self.element_bytes


def decode_raw_array(
    buf: bytes,
    address: int,
    count: int,
    element_bits: int,
    signed: bool,
    lsb_first: bool = True,
) -> Tuple[int, ...]:
    endian = "<" if lsb_first else ">"
    if element_bits == 8:
        code = "b" if signed else "B"
    elif element_bits == 16:
        code = "h" if signed else "H"
    elif element_bits == 32:
        code = "i" if signed else "I"
    else:
        raise ValueError(f"Unsupported element_bits: {element_bits}")
    return struct.unpack_from(f"{endian}{count}{code}", buf, address)


def read_item_physical(
    item: XdfItem, buf: bytes, use_aligned: bool = True
) -> Tuple[List[List[float]], Optional[List[float]], Optional[List[float]]]:
    """Return (z_matrix [rows][cols], x_axis_vals, y_axis_vals) in physical units."""
    addr = item.aligned_address if (use_aligned and item.aligned_address is not None) else item.hn_address
    total = item.row_count * item.col_count
    raw = decode_raw_array(
        buf, addr, total, item.element_bits, item.is_signed, item.is_lsb_first
    )
    phys = [item.math.eval(v) for v in raw]
    z_mat: List[List[float]] = []
    for r in range(item.row_count):
        z_mat.append(phys[r * item.col_count : (r + 1) * item.col_count])

    x_vals: Optional[List[float]] = None
    if item.x_axis is not None:
        xa = item.aligned_x_address if (use_aligned and item.aligned_x_address is not None) else item.x_axis.address
        if xa is not None and item.x_axis.count > 0:
            x_raw = decode_raw_array(
                buf,
                xa,
                item.x_axis.count,
                item.x_axis.element_bits,
                item.x_axis.is_signed,
                item.x_axis.is_lsb_first,
            )
            x_vals = [item.x_axis.math.eval(v) for v in x_raw]
        elif item.x_axis.labels:
            x_vals = [float(i) for i in range(len(item.x_axis.labels))]

    y_vals: Optional[List[float]] = None
    if item.y_axis is not None:
        ya = item.aligned_y_address if (use_aligned and item.aligned_y_address is not None) else item.y_axis.address
        if ya is not None and item.y_axis.count > 0:
            y_raw = decode_raw_array(
                buf,
                ya,
                item.y_axis.count,
                item.y_axis.element_bits,
                item.y_axis.is_signed,
                item.y_axis.is_lsb_first,
            )
            y_vals = [item.y_axis.math.eval(v) for v in y_raw]
        elif item.y_axis.labels:
            y_vals = [float(i) for i in range(len(item.y_axis.labels))]

    return z_mat, x_vals, y_vals


def parse_xdf(xdf_path: Path) -> Tuple[List[XdfItem], Dict[int, str]]:
    """Parse XDF and deduplicate items registered across multiple categories."""
    tree = ET.parse(xdf_path)
    root = tree.getroot()

    categories: Dict[int, str] = {}
    for cat_el in root.findall("XDFHEADER/CATEGORY"):
        idx = int(cat_el.attrib["index"], 16)
        categories[idx] = cat_el.attrib.get("name", f"CAT_{idx}")

    dedup: Dict[Tuple[str, int, str], XdfItem] = {}

    for el in root:
        if el.tag not in ("XDFCONSTANT", "XDFTABLE"):
            continue
        title = (el.findtext("title") or "").strip()
        desc = (el.findtext("description") or "").strip()

        cat_names: List[str] = []
        for cmem in el.findall("CATEGORYMEM"):
            # TunerPro XDF CATEGORYMEM category attribute is 1-based index
            c_idx = int(cmem.attrib.get("category", "0")) - 1
            c_full = categories.get(c_idx, f"CAT_{c_idx}")
            c_short = c_full.split(":")[0].strip()
            if c_short not in cat_names:
                cat_names.append(c_short)

        if el.tag == "XDFCONSTANT":
            ed = el.find("EMBEDDEDDATA")
            if ed is None or "mmedaddress" not in ed.attrib:
                continue
            addr = int(ed.attrib["mmedaddress"], 16)
            bits = int(ed.attrib.get("mmedelementsizebits", "8"))
            tflags = int(ed.attrib.get("mmedtypeflags", "0x0"), 16)
            units = (el.findtext("units") or "").strip()
            dec = int(el.findtext("decimalpl") or "2")
            math_el = el.find("MATH")
            eq = math_el.attrib.get("equation", "X") if math_el is not None else "X"

            key = ("CONSTANT", addr, title)
            if key in dedup:
                for cn in cat_names:
                    if cn not in dedup[key].categories:
                        dedup[key].categories.append(cn)
                continue

            dedup[key] = XdfItem(
                kind="CONSTANT",
                title=title,
                description=desc,
                categories=cat_names,
                hn_address=addr,
                element_bits=bits,
                type_flags=tflags,
                units=units,
                decimal_places=dec,
                math=MathConv.from_equation(eq),
            )

        elif el.tag == "XDFTABLE":
            axes: Dict[str, XdfAxis] = {}
            for ax_el in el.findall("XDFAXIS"):
                ax_id = ax_el.attrib["id"]
                ed = ax_el.find("EMBEDDEDDATA")
                if ed is None:
                    continue
                ax_addr = int(ed.attrib["mmedaddress"], 16) if "mmedaddress" in ed.attrib else None
                bits = int(ed.attrib.get("mmedelementsizebits", "8"))
                tflags = int(ed.attrib.get("mmedtypeflags", "0x0"), 16)
                stride = int(ed.attrib.get("mmedmajorstridebits", "0"))
                rcount = int(ed.attrib.get("mmedrowcount", "1"))
                ccount = int(ed.attrib.get("mmedcolcount", "1"))
                icount = int(ax_el.findtext("indexcount") or (str(ccount) if ax_id == "x" else str(rcount)))
                units = (ax_el.findtext("units") or "").strip()
                dec = int(ax_el.findtext("decimalpl") or "2")
                math_el = ax_el.find("MATH")
                eq = math_el.attrib.get("equation", "X") if math_el is not None else "X"
                labels = [lb.attrib.get("value", "") for lb in ax_el.findall("LABEL")]
                has_embed = ax_el.find("embedinfo") is not None

                axes[ax_id] = XdfAxis(
                    axis_id=ax_id,
                    address=ax_addr,
                    element_bits=bits,
                    count=icount,
                    row_count=rcount,
                    col_count=ccount,
                    type_flags=tflags,
                    stride_bits=stride,
                    units=units,
                    decimal_places=dec,
                    math=MathConv.from_equation(eq),
                    labels=labels,
                    is_embedded_link=has_embed,
                )

            if "z" not in axes or axes["z"].address is None:
                continue
            z_ax = axes["z"]
            addr = z_ax.address
            key = ("TABLE", addr, title)
            if key in dedup:
                for cn in cat_names:
                    if cn not in dedup[key].categories:
                        dedup[key].categories.append(cn)
                continue

            dedup[key] = XdfItem(
                kind="TABLE",
                title=title,
                description=desc,
                categories=cat_names,
                hn_address=addr,
                element_bits=z_ax.element_bits,
                type_flags=z_ax.type_flags,
                units=z_ax.units,
                decimal_places=z_ax.decimal_places,
                math=z_ax.math,
                row_count=z_ax.row_count,
                col_count=z_ax.col_count,
                x_axis=axes.get("x"),
                y_axis=axes.get("y"),
                z_axis=z_ax,
            )

    items = sorted(dedup.values(), key=lambda it: (it.hn_address, 0 if it.kind == "CONSTANT" else 1, it.title))
    return items, categories
