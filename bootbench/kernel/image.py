"""The headers of a kernel's image."""

import struct

# A zImage's magic, and where it is.
ZIMAGE_MAGIC, ZIMAGE_MAGIC_AT = 0x016F2818, 0x24
# An arm64 Image header: the image's size at +0x10, and its magic at +0x38.
IMAGE_SIZE_AT, IMAGE_MAGIC_AT, ARM64_MAGIC = 0x10, 0x38, b"ARMd"


def image_size(head: bytes) -> int:
    """The size an arm64 Image header gives, or 0; `head` is its first bytes."""
    if head[IMAGE_MAGIC_AT : IMAGE_MAGIC_AT + 4] != ARM64_MAGIC:
        return 0
    (size,) = struct.unpack_from("<Q", head, IMAGE_SIZE_AT)
    return size
