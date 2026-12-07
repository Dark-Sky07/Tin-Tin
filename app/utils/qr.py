"""
TinTin VPN Bot - QR Code generation for config links
"""
import io
import logging

import qrcode

logger = logging.getLogger(__name__)


def make_qr(text: str) -> io.BytesIO | None:
    """Generate QR PNG bytes for text. Returns BytesIO or None."""
    try:
        img = qrcode.make(text)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return buf
    except Exception as e:
        logger.warning("QR generation failed: %s", e)
        return None
