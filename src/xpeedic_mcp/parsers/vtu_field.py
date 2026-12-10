import base64
import re
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

Array = NDArray[Any]
ComplexLayout = Literal["split", "interleaved"]
TYPES = {
    "Float32": "f4",
    "Float64": "f8",
    "Int8": "i1",
    "UInt8": "u1",
    "Int16": "i2",
    "UInt16": "u2",
    "Int32": "i4",
    "UInt32": "u4",
    "Int64": "i8",
    "UInt64": "u8",
}
APPENDED = re.compile(rb"<AppendedData\b[^>]*\bencoding\s*=\s*['\"](raw|base64)['\"][^>]*>\s*_")
MAX_ARRAY_BYTES = 256 * 1024**2


def read_xml(path: Path) -> tuple[ET.Element, bytes, bool]:
    if path.stat().st_size > MAX_ARRAY_BYTES:
        raise ValueError("VTK XML file exceeds 256 MiB")
    content = path.read_bytes()
    appended = b""
    encoded = False
    if match := APPENDED.search(content):
        end = content.rfind(b"</AppendedData>")
        if end < match.end():
            raise ValueError("Unterminated VTK appended data")
        appended = content[match.end() : end]
        encoded = match[1] == b"base64"
        if encoded:
            appended = b"".join(appended.split())
        content = content[: match.end()] + content[end:]
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", content, re.I):
        raise ValueError("DTD declarations are not supported in VTK files")
    return ET.fromstring(content), appended, encoded


def _b64_size(size: int) -> int:
    return (size + 2) // 3 * 4


class Decoder:
    def __init__(self, root: ET.Element, appended: bytes, encoded: bool) -> None:
        order = root.get("byte_order", "LittleEndian")
        endian = {"LittleEndian": "<", "BigEndian": ">"}.get(order)
        bits = {"UInt32": "u4", "UInt64": "u8"}.get(root.get("header_type", "UInt32"))
        if endian is None or bits is None:
            raise ValueError("Unsupported VTK byte order or header width")
        self.endian = endian
        self.header = np.dtype(endian + bits)
        self.compressor = root.get("compressor")
        if self.compressor not in (None, "vtkZLibDataCompressor"):
            raise ValueError(f"Unsupported VTK compressor: {self.compressor}")
        self.appended = appended
        self.encoded = encoded

    def _payload(self, data: bytes, encoded: bool, expected: int) -> bytes:
        word = self.header.itemsize

        def header(count: int) -> Array:
            window = base64.b64decode(data[: _b64_size(word * count)]) if encoded else data
            if len(window) < word * count:
                raise ValueError("Truncated VTK binary header")
            return np.frombuffer(window, dtype=self.header, count=count)

        if self.compressor is None:
            size = int(header(1)[0])
            if size != expected:
                raise ValueError("VTK binary data size differs from the declared tuple count")
            if not encoded:
                return data[word : word + size]
            length = _b64_size(word + size)
            block = base64.b64decode(data[:length])
            if len(block) >= word + size:
                return block[word : word + size]
            start = _b64_size(word)
            return base64.b64decode(data[start : start + _b64_size(size)])
        count, full_size, final_size = map(int, header(3))
        if count > 100_000 or (count and not full_size):
            raise ValueError("Invalid VTK block count")
        last = final_size or full_size
        expanded = (count - 1) * full_size + last if count else 0
        if expanded != expected or (count and last > full_size):
            raise ValueError("VTK compressed data size differs from the declared tuple count")
        sizes = list(map(int, header(3 + count)[3:]))
        start = (3 + count) * word
        compressed_size = sum(sizes)
        if encoded:
            encoded_start = _b64_size(start)
            payload = base64.b64decode(
                data[encoded_start : encoded_start + _b64_size(compressed_size)]
            )
            if len(payload) != compressed_size and b"=" not in data[:encoded_start]:
                payload = base64.b64decode(data[: _b64_size(start + compressed_size)])[start:]
        else:
            payload = data[start : start + compressed_size]
        offset = 0
        decoded = bytearray()
        for index, size in enumerate(sizes):
            length = last if index == count - 1 else full_size
            stream = zlib.decompressobj()
            block = stream.decompress(payload[offset : offset + size], length + 1)
            if len(block) != length or not stream.eof or stream.unused_data:
                raise ValueError("VTK zlib block size or stream boundary is invalid")
            decoded.extend(block)
            offset += size
        return bytes(decoded)

    def array(self, tag: ET.Element, tuples: int, components: int) -> Array:
        kind = TYPES.get(tag.get("type", ""))
        if kind is None:
            raise ValueError("Unsupported VTK DataArray type")
        dtype = np.dtype(self.endian + kind)
        expected = tuples * components * dtype.itemsize
        if not 0 <= expected <= MAX_ARRAY_BYTES:
            raise ValueError("VTK DataArray exceeds 256 MiB")
        form = tag.get("format", "ascii").lower()
        body = tag.text or ""
        if form == "ascii":
            values = np.fromstring(body, dtype=dtype, sep=" ")
        elif form in {"binary", "appended"}:
            if form == "appended":
                offset = int(tag.attrib["offset"])
                if not 0 <= offset < len(self.appended):
                    raise ValueError("VTK appended offset is out of range")
                data, encoded = self.appended[offset:], self.encoded
            else:
                data, encoded = "".join(body.split()).encode("ascii"), True
            values = np.frombuffer(self._payload(data, encoded, expected), dtype=dtype)
        else:
            raise ValueError(f"Unsupported VTK DataArray format: {form}")
        if len(values) != tuples * components or not np.isfinite(values).all():
            raise ValueError("VTK DataArray tuple count or value is invalid")
        return values.reshape(tuples, components)


def stats(values: Array) -> dict[str, float]:
    return {
        "min": float(np.min(values)),
        "max": float(np.max(values)),
        "mean": float(np.mean(values)),
        "rms": float(np.sqrt(np.mean(values**2))),
    }


def _vtu(path: Path, selector: str | None, layout: ComplexLayout, limit: int) -> dict[str, Any]:
    root, appended, encoded = read_xml(path)
    if root.get("type") != "UnstructuredGrid":
        raise ValueError("Expected a VTK UnstructuredGrid")
    decoder = Decoder(root, appended, encoded)
    npoints = ncells = field_count = 0
    fields: list[dict[str, Any]] = []
    bounds = []
    pieces = root.findall("./UnstructuredGrid/Piece")
    if not pieces:
        raise ValueError("VTU contains no mesh pieces")
    for index, piece in enumerate(pieces):
        points, cells = (int(piece.attrib[key]) for key in ("NumberOfPoints", "NumberOfCells"))
        if min(points, cells) < 0:
            raise ValueError("VTU tuple counts must be nonnegative")
        npoints += points
        ncells += cells
        if points:
            tag = piece.find("./Points/DataArray")
            if tag is None or int(tag.get("NumberOfComponents", "3")) != 3:
                raise ValueError("VTU piece lacks three-component point coordinates")
            xyz = decoder.array(tag, points, 3)
            bounds.append((xyz.min(axis=0), xyz.max(axis=0)))
        for location, count in (("PointData", points), ("CellData", cells)):
            for tag in piece.findall(f"./{location}/DataArray"):
                name = tag.get("Name", "")
                components = int(tag.get("NumberOfComponents", "1"))
                if components not in (3, 6) or (selector is not None and selector != name):
                    continue
                field_count += 1
                if len(fields) >= limit or not count:
                    continue
                values = decoder.array(tag, count, components).astype(np.float64)
                if components == 6:
                    real, imag = (
                        (values[:, :3], values[:, 3:])
                        if layout == "split"
                        else (values[:, ::2], values[:, 1::2])
                    )
                    values = np.hypot(real, imag)
                amplitudes = np.abs(values)
                fields.append(
                    {
                        "name": name,
                        "location": location,
                        "piece": index,
                        "tuples": count,
                        "components": {key: stats(amplitudes[:, i]) for i, key in enumerate("xyz")},
                        "magnitude": stats(np.linalg.norm(values, axis=1)),
                    }
                )
    bbox = (
        {
            "min": np.min([b[0] for b in bounds], axis=0).tolist(),
            "max": np.max([b[1] for b in bounds], axis=0).tolist(),
        }
        if bounds
        else None
    )
    return {
        "path": str(path),
        "point_count": npoints,
        "cell_count": ncells,
        "bounds": bbox,
        "field_count": field_count,
        "fields": fields,
    }


def read_field(
    path: Path,
    file_access: Callable[[Path], Path],
    selector: str | None = None,
    layout: ComplexLayout = "split",
    max_blocks: int = 12,
    max_fields: int = 16,
) -> dict[str, Any]:
    def visit(source: Path, stack: frozenset[Path], depth: int) -> list[tuple[str, Path]]:
        if source in stack or depth > 12:
            raise ValueError("Cyclic or excessively nested VTM manifest")
        if source.suffix.lower() == ".vtu":
            return [(source.stem, source)]
        root, _, _ = read_xml(source)
        if root.get("type") != "vtkMultiBlockDataSet":
            raise ValueError("Expected a vtkMultiBlockDataSet manifest")
        out = []
        for dataset in root.iter("DataSet"):
            if "file" not in dataset.attrib:
                continue
            reference = Path(dataset.attrib["file"])
            if (
                reference.anchor
                or ".." in reference.parts
                or reference.suffix.lower() not in (".vtu", ".vtm")
            ):
                raise ValueError("VTM references must be local relative VTU/VTM paths")
            target = file_access(source.parent / reference)
            if target.suffix.lower() not in (".vtu", ".vtm"):
                raise ValueError("VTM reference does not resolve to a VTU or VTM file")
            for name, file in visit(target, stack | {source}, depth + 1):
                out.append((dataset.get("name", name), file))
                if len(out) > 4096:
                    raise ValueError("VTM contains more than 4096 datasets")
        return out

    leaves = visit(path, frozenset(), 0)
    blocks = []
    remaining = max_fields
    for name, target in leaves[:max_blocks]:
        block = _vtu(target, selector, layout, remaining)
        remaining -= len(block["fields"])
        blocks.append({"name": name, **block})
    return {
        "path": str(path),
        "block_count": len(leaves),
        "returned_block_count": len(blocks),
        "point_count_in_blocks": sum(block["point_count"] for block in blocks),
        "cell_count_in_blocks": sum(block["cell_count"] for block in blocks),
        "blocks": blocks,
    }
