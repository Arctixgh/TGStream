import os
import tempfile
import unittest

from tgstream.helpers.hls_session import (
    _PTS_MASK,
    _extract_pmt_signature,
    _inspect_ts_segment,
    _parse_ts33,
    _write_ts33,
)


def _pad_ts(payload: bytes, pid: int, pusi: bool = True) -> bytearray:
    pkt = bytearray(b"\xff" * 188)
    pkt[0] = 0x47
    pkt[1] = (0x40 if pusi else 0x00) | ((pid >> 8) & 0x1F)
    pkt[2] = pid & 0xFF
    pkt[3] = 0x10  # payload only, no adaptation field
    pkt[4 : 4 + len(payload)] = payload
    return pkt


def _build_pat_packet(pmt_pid: int = 0x1000) -> bytearray:
    # pointer=0, table_id=0x00, section_len=13, ts_id=1, sec=0, last=0, prog=1 -> pmt_pid, 4-byte CRC
    sec = bytearray([
        0x00,
        0x00, 0xB0, 13,
        0x00, 0x01, 0xC1, 0x00, 0x00,
        0x00, 0x01, 0xE0 | ((pmt_pid >> 8) & 0x1F), pmt_pid & 0xFF,
        0x00, 0x00, 0x00, 0x00,
    ])
    return _pad_ts(bytes(sec), pid=0x0000)


def _build_pmt_packet(pmt_pid: int = 0x1000) -> bytearray:
    # Video H264 (0x1B, pid 0x0100), Audio AAC eng (0x0F, pid 0x0101), Audio AAC hin (0x0F, pid 0x0102)
    streams = bytes([
        0x1B, 0xE1, 0x00, 0xF0, 0x00,
        0x0F, 0xE1, 0x01, 0xF0, 0x06, 0x0A, 0x04, ord("e"), ord("n"), ord("g"), 0x00,
        0x0F, 0xE1, 0x02, 0xF0, 0x06, 0x0A, 0x04, ord("h"), ord("i"), ord("n"), 0x00,
    ])
    sec_len = 9 + len(streams) + 4
    sec = bytearray([
        0x00,
        0x02, 0xB0 | ((sec_len >> 8) & 0x0F), sec_len & 0xFF,
        0x00, 0x01, 0xC1, 0x00, 0x00,
        0xE1, 0x00, 0xF0, 0x00,
    ])
    sec.extend(streams)
    sec.extend(b"\x00\x00\x00\x00")
    return _pad_ts(bytes(sec), pid=pmt_pid)


def _build_pes_pts_packet(pid: int, stream_id: int, pts: int) -> bytearray:
    pes = bytearray(14)
    pes[0:4] = bytes([0x00, 0x00, 0x01, stream_id])
    pes[6] = 0x80
    pes[7] = 0x80  # PTS only
    pes[8] = 5
    pes[9:14] = bytes([0x21, 0x00, 0x01, 0x00, 0x01])
    _write_ts33(pes, 9, pts)
    return _pad_ts(bytes(pes), pid=pid)


class TestHLSSessionTS(unittest.TestCase):
    def test_ts33_roundtrip_and_mask(self):
        for val in (0, 90_000, 123_456_789, _PTS_MASK):
            buf = bytearray([0x21, 0x00, 0x01, 0x00, 0x01])
            _write_ts33(buf, 0, val)
            self.assertEqual(_parse_ts33(buf, 0), val & _PTS_MASK)

    def test_pmt_signature_and_segment_inspection(self):
        ts_bytes = (
            _build_pat_packet(0x1000)
            + _build_pmt_packet(0x1000)
            + _build_pes_pts_packet(0x0100, 0xE0, 180_000)
            + _build_pes_pts_packet(0x0101, 0xC0, 270_000)
        )
        sig = _extract_pmt_signature(ts_bytes)
        self.assertEqual(
            sig,
            ((0x1B, 0x0100, ""), (0x0F, 0x0101, "eng"), (0x0F, 0x0102, "hin")),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            seg = os.path.join(tmpdir, "seg0.ts")
            with open(seg, "wb") as f:
                f.write(ts_bytes)
            min_pts, max_pts, parsed_sig = _inspect_ts_segment(seg)
            self.assertEqual(min_pts, 180_000)
            self.assertEqual(max_pts, 270_000)
            self.assertEqual(parsed_sig, sig)


if __name__ == "__main__":
    unittest.main()
