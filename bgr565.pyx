# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
# BGR uint8 (H,W,3) -> BGR565 little-endian uint16 bytes
# 用 C 指针逐像素转换，避免 numpy 每次分配 3 个中间 uint16 数组。
# 可选 8x8 Bayer 有序抖动：纯黑/纯白不受影响，只在中间调打散 565 量化色带。
import numpy as np
cimport numpy as np
from libc.stdint cimport uint8_t, uint16_t, uint32_t

np.import_array()

# 标准 8x8 Bayer 阈值矩阵（行优先 [y*8+x]），值域 0..63
cdef extern from *:
    """
    static const unsigned char CS80_BAYER8[64] = {
         0, 32,  8, 40,  2, 34, 10, 42,
        48, 16, 56, 24, 50, 18, 58, 26,
        12, 44,  4, 36, 14, 46,  6, 38,
        60, 28, 52, 20, 62, 30, 54, 22,
         3, 35, 11, 43,  1, 33,  9, 41,
        51, 19, 59, 27, 49, 17, 57, 25,
        15, 47,  7, 39, 13, 45,  5, 37,
        63, 31, 55, 23, 61, 29, 53, 21
    };
    """
    const unsigned char CS80_BAYER8[64]


def bgr565(np.ndarray[np.uint8_t, ndim=3, mode="c"] raw not None, int dither=1):
    cdef Py_ssize_t h = raw.shape[0], w = raw.shape[1]
    cdef Py_ssize_t n = h * w
    cdef uint8_t* src = <uint8_t*> np.PyArray_DATA(raw)
    # 直接产出 bytes，小端 uint16 等价于低字节在前
    cdef np.ndarray[np.uint8_t, ndim=1, mode="c"] out = np.empty(n * 2, dtype=np.uint8)
    cdef uint8_t* dst = <uint8_t*> np.PyArray_DATA(out)
    cdef Py_ssize_t i, j, by
    cdef unsigned int y, x
    cdef int d, vb, vg, vr
    cdef uint32_t v
    cdef uint8_t b, g, r

    if dither:
        j = 0
        for y in range(h):
            by = (y & 7) << 3
            for x in range(w):
                b = src[0]; g = src[1]; r = src[2]
                src += 3
                # d = 阈值 - 32，范围 [-32,31]
                # B/R 是 5bit（步长 8）=> 偏移 d>>3 ∈ [-4,3]
                # G   是 6bit（步长 4）=> 偏移 d>>4 ∈ [-2,1]
                d = <int>CS80_BAYER8[by + (x & 7)] - 32
                vb = <int>b + (d >> 3)
                vg = <int>g + (d >> 4)
                vr = <int>r + (d >> 3)
                if vb < 0: vb = 0
                elif vb > 255: vb = 255
                if vg < 0: vg = 0
                elif vg > 255: vg = 255
                if vr < 0: vr = 0
                elif vr > 255: vr = 255
                v = ((<uint32_t>(vb >> 3) << 11) |
                     (<uint32_t>(vg >> 2) << 5) |
                     (<uint32_t>(vr >> 3)))
                dst[j] = <uint8_t>v
                dst[j + 1] = <uint8_t>(v >> 8)
                j += 2
    else:
        j = 0
        for i in range(n):
            b = src[0]; g = src[1]; r = src[2]
            src += 3
            v = ((<uint32_t>b >> 3) << 11) | ((<uint32_t>g >> 2) << 5) | (<uint32_t>r >> 3)
            dst[j] = <uint8_t>v
            dst[j + 1] = <uint8_t>(v >> 8)
            j += 2
    return out
