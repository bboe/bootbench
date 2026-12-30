import struct

from bootbench.kernel import image as images


def test_image_size_is_an_arm64_images_own():
    head = bytearray(0x40)
    struct.pack_into("<Q", head, images.IMAGE_SIZE_AT, 0x1234000)
    assert images.image_size(bytes(head)) == 0
    head[images.IMAGE_MAGIC_AT :] = images.ARM64_MAGIC + bytes(4)
    assert images.image_size(bytes(head)) == 0x1234000
