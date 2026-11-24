/* Width abstraction for the host kernels: VW=512 (zmm) or VW=256 (ymm with
 * AVX-512VL). Every kernel is written once against these wrappers so the
 * 256-bit and 512-bit builds execute the same algorithm (review R4). */
#ifndef HK_SIMD_H
#define HK_SIMD_H
#include <immintrin.h>
#include <stdint.h>

#ifndef VW
#define VW 512
#endif

#define HK_INLINE static inline __attribute__((always_inline))

#if VW == 512
#define NL 16 /* 32-bit lanes */
typedef __m512 vf;
typedef __m512i vi;
typedef __mmask16 vm;
typedef __mmask32 vmw;
typedef __m512bh vbh;
HK_INLINE vf f_zero(void) { return _mm512_setzero_ps(); }
HK_INLINE vf f_set1(float x) { return _mm512_set1_ps(x); }
HK_INLINE vf f_ld(const float *p) { return _mm512_loadu_ps(p); }
HK_INLINE void f_st(float *p, vf v) { _mm512_storeu_ps(p, v); }
HK_INLINE void f_st_mask(float *p, vm m, vf v) { _mm512_mask_storeu_ps(p, m, v); }
HK_INLINE vf f_add(vf a, vf b) { return _mm512_add_ps(a, b); }
HK_INLINE vf f_sub(vf a, vf b) { return _mm512_sub_ps(a, b); }
HK_INLINE vf f_mul(vf a, vf b) { return _mm512_mul_ps(a, b); }
HK_INLINE vf f_max(vf a, vf b) { return _mm512_max_ps(a, b); }
HK_INLINE vf f_fma(vf a, vf b, vf c) { return _mm512_fmadd_ps(a, b, c); }
HK_INLINE vf f_scalef(vf a, vf b) { return _mm512_scalef_ps(a, b); }
HK_INLINE vf f_rne(vf a) { return _mm512_roundscale_ps(a, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC); }
HK_INLINE float f_hsum(vf a) { return _mm512_reduce_add_ps(a); }
HK_INLINE float f_hmax(vf a) { return _mm512_reduce_max_ps(a); }
HK_INLINE vf f_from_i(vi a) { return _mm512_cvtepi32_ps(a); }
HK_INLINE vi i_from_f(vf a) { return _mm512_cvtps_epi32(a); }
HK_INLINE vi f_bits(vf a) { return _mm512_castps_si512(a); }
HK_INLINE vf i_asf(vi a) { return _mm512_castsi512_ps(a); }
HK_INLINE vi i_zero(void) { return _mm512_setzero_si512(); }
HK_INLINE vi i_set1(int32_t x) { return _mm512_set1_epi32(x); }
HK_INLINE vi i_set1w(int16_t x) { return _mm512_set1_epi16(x); }
HK_INLINE vi i_ld(const void *p) { return _mm512_loadu_si512(p); }
HK_INLINE void i_st(void *p, vi v) { _mm512_storeu_si512(p, v); }
HK_INLINE vi i_add(vi a, vi b) { return _mm512_add_epi32(a, b); }
HK_INLINE vi i_sub(vi a, vi b) { return _mm512_sub_epi32(a, b); }
HK_INLINE vi i_and(vi a, vi b) { return _mm512_and_si512(a, b); }
HK_INLINE vi i_slli(vi a, int n) { return _mm512_slli_epi32(a, n); }
HK_INLINE vi i_min(vi a, vi b) { return _mm512_min_epi32(a, b); }
HK_INLINE vi i_max(vi a, vi b) { return _mm512_max_epi32(a, b); }
HK_INLINE vi i_srli(vi a, int n) { return _mm512_srli_epi32(a, n); }
#define i_tern(a, b, c, imm) _mm512_ternarylogic_epi32(a, b, c, imm)
HK_INLINE vm i_ge_u(vi a, vi b) { return _mm512_cmpge_epu32_mask(a, b); }
HK_INLINE vm i_lt_u(vi a, vi b) { return _mm512_cmplt_epu32_mask(a, b); }
HK_INLINE vm i_gt_u(vi a, vi b) { return _mm512_cmpgt_epu32_mask(a, b); }
HK_INLINE vm i_eq(vi a, vi b) { return _mm512_cmpeq_epi32_mask(a, b); }
HK_INLINE vi i_maskz_add(vm m, vi a, vi b) { return _mm512_maskz_add_epi32(m, a, b); }
HK_INLINE vi i_mask_add(vi s, vm m, vi a, vi b) { return _mm512_mask_add_epi32(s, m, a, b); }
HK_INLINE vi i_mask_mov(vi s, vm m, vi a) { return _mm512_mask_mov_epi32(s, m, a); }
HK_INLINE vi ld_u8x(const uint8_t *p) { return _mm512_cvtepu8_epi32(_mm_loadu_si128((const __m128i *)p)); }
HK_INLINE vi ld_s8x(const uint8_t *p) { return _mm512_cvtepi8_epi32(_mm_loadu_si128((const __m128i *)p)); }
HK_INLINE void st_n8(uint8_t *p, vi v) { _mm_storeu_si128((__m128i *)p, _mm512_cvtepi32_epi8(v)); }
/* 16-bit word domain (2*NL lanes) */
HK_INLINE vi ld_u8w(const uint8_t *p) { return _mm512_cvtepu8_epi16(_mm256_loadu_si256((const __m256i *)p)); }
HK_INLINE vi ld_s8w(const uint8_t *p) { return _mm512_cvtepi8_epi16(_mm256_loadu_si256((const __m256i *)p)); }
HK_INLINE vi w_add(vi a, vi b) { return _mm512_add_epi16(a, b); }
HK_INLINE vi w_widen_lo(vi a) { return _mm512_cvtepi16_epi32(_mm512_castsi512_si256(a)); }
HK_INLINE vi w_widen_hi(vi a) { return _mm512_cvtepi16_epi32(_mm512_extracti64x4_epi64(a, 1)); }
HK_INLINE vi w_and(vi a, vi b) { return _mm512_and_si512(a, b); }
HK_INLINE vi w_slli(vi a, int n) { return _mm512_slli_epi16(a, n); }
HK_INLINE vmw w_ge_u(vi a, vi b) { return _mm512_cmpge_epu16_mask(a, b); }
HK_INLINE vmw w_eq(vi a, vi b) { return _mm512_cmpeq_epi16_mask(a, b); }
HK_INLINE vi w_maskz_add(vmw m, vi a, vi b) { return _mm512_maskz_add_epi16(m, a, b); }
HK_INLINE vi w_mask_add(vi s, vmw m, vi a, vi b) { return _mm512_mask_add_epi16(s, m, a, b); }
HK_INLINE vi w_mask_mov(vi s, vmw m, vi a) { return _mm512_mask_mov_epi16(s, m, a); }
HK_INLINE vi dpbusd(vi acc, vi a_u8, vi b_s8) { return _mm512_dpbusd_epi32(acc, a_u8, b_s8); }
HK_INLINE vf dpbf16(vf acc, vi a, vi b) { return _mm512_dpbf16_ps(acc, (vbh)a, (vbh)b); }
/* bytes */
#define NB 64
HK_INLINE vi b_lo8(vi a, vi b) { return _mm512_unpacklo_epi8(a, b); }
HK_INLINE vi b_hi8(vi a, vi b) { return _mm512_unpackhi_epi8(a, b); }
HK_INLINE vi b_lo16(vi a, vi b) { return _mm512_unpacklo_epi16(a, b); }
HK_INLINE vi b_hi16(vi a, vi b) { return _mm512_unpackhi_epi16(a, b); }
HK_INLINE vi b_lo32(vi a, vi b) { return _mm512_unpacklo_epi32(a, b); }
HK_INLINE vi b_hi32(vi a, vi b) { return _mm512_unpackhi_epi32(a, b); }
HK_INLINE vi b_gf_tr(vi data) {
    return _mm512_gf2p8affine_epi64_epi8(_mm512_set1_epi64(0x8040201008040201ULL), data, 0);
}
/* store 128-bit lane L of v at p + L*stride */
HK_INLINE void st_lanes(uint8_t *p, long stride, vi v) {
    _mm_storeu_si128((__m128i *)(p + 0 * stride), _mm512_extracti32x4_epi32(v, 0));
    _mm_storeu_si128((__m128i *)(p + 1 * stride), _mm512_extracti32x4_epi32(v, 1));
    _mm_storeu_si128((__m128i *)(p + 2 * stride), _mm512_extracti32x4_epi32(v, 2));
    _mm_storeu_si128((__m128i *)(p + 3 * stride), _mm512_extracti32x4_epi32(v, 3));
}
/* sum lanes l == j (mod u) into lanes 0..u-1 (u in 1,2,4,8,16) */
HK_INLINE vf f_fold_u(vf a, int u) {
    if (u <= 8) a = _mm512_add_ps(a, _mm512_shuffle_f32x4(a, a, 0x4E));
    if (u <= 4) a = _mm512_add_ps(a, _mm512_shuffle_f32x4(a, a, 0xB1));
    if (u <= 2) a = _mm512_add_ps(a, _mm512_permute_ps(a, 0x4E));
    if (u <= 1) a = _mm512_add_ps(a, _mm512_permute_ps(a, 0xB1));
    return a;
}
#elif VW == 256
#define NL 8
typedef __m256 vf;
typedef __m256i vi;
typedef __mmask8 vm;
typedef __mmask16 vmw;
typedef __m256bh vbh;
HK_INLINE vf f_zero(void) { return _mm256_setzero_ps(); }
HK_INLINE vf f_set1(float x) { return _mm256_set1_ps(x); }
HK_INLINE vf f_ld(const float *p) { return _mm256_loadu_ps(p); }
HK_INLINE void f_st(float *p, vf v) { _mm256_storeu_ps(p, v); }
HK_INLINE void f_st_mask(float *p, vm m, vf v) { _mm256_mask_storeu_ps(p, m, v); }
HK_INLINE vf f_add(vf a, vf b) { return _mm256_add_ps(a, b); }
HK_INLINE vf f_sub(vf a, vf b) { return _mm256_sub_ps(a, b); }
HK_INLINE vf f_mul(vf a, vf b) { return _mm256_mul_ps(a, b); }
HK_INLINE vf f_max(vf a, vf b) { return _mm256_max_ps(a, b); }
HK_INLINE vf f_fma(vf a, vf b, vf c) { return _mm256_fmadd_ps(a, b, c); }
HK_INLINE vf f_scalef(vf a, vf b) { return _mm256_scalef_ps(a, b); }
HK_INLINE vf f_rne(vf a) { return _mm256_roundscale_ps(a, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC); }
HK_INLINE float f_hsum(vf a) {
    __m128 s = _mm_add_ps(_mm256_castps256_ps128(a), _mm256_extractf128_ps(a, 1));
    s = _mm_add_ps(s, _mm_movehl_ps(s, s));
    s = _mm_add_ss(s, _mm_movehdup_ps(s));
    return _mm_cvtss_f32(s);
}
HK_INLINE float f_hmax(vf a) {
    __m128 s = _mm_max_ps(_mm256_castps256_ps128(a), _mm256_extractf128_ps(a, 1));
    s = _mm_max_ps(s, _mm_movehl_ps(s, s));
    s = _mm_max_ss(s, _mm_movehdup_ps(s));
    return _mm_cvtss_f32(s);
}
HK_INLINE vf f_from_i(vi a) { return _mm256_cvtepi32_ps(a); }
HK_INLINE vi i_from_f(vf a) { return _mm256_cvtps_epi32(a); }
HK_INLINE vi f_bits(vf a) { return _mm256_castps_si256(a); }
HK_INLINE vf i_asf(vi a) { return _mm256_castsi256_ps(a); }
HK_INLINE vi i_zero(void) { return _mm256_setzero_si256(); }
HK_INLINE vi i_set1(int32_t x) { return _mm256_set1_epi32(x); }
HK_INLINE vi i_set1w(int16_t x) { return _mm256_set1_epi16(x); }
HK_INLINE vi i_ld(const void *p) { return _mm256_loadu_si256((const __m256i *)p); }
HK_INLINE void i_st(void *p, vi v) { _mm256_storeu_si256((__m256i *)p, v); }
HK_INLINE vi i_add(vi a, vi b) { return _mm256_add_epi32(a, b); }
HK_INLINE vi i_sub(vi a, vi b) { return _mm256_sub_epi32(a, b); }
HK_INLINE vi i_and(vi a, vi b) { return _mm256_and_si256(a, b); }
HK_INLINE vi i_slli(vi a, int n) { return _mm256_slli_epi32(a, n); }
HK_INLINE vi i_min(vi a, vi b) { return _mm256_min_epi32(a, b); }
HK_INLINE vi i_max(vi a, vi b) { return _mm256_max_epi32(a, b); }
HK_INLINE vi i_srli(vi a, int n) { return _mm256_srli_epi32(a, n); }
#define i_tern(a, b, c, imm) _mm256_ternarylogic_epi32(a, b, c, imm)
HK_INLINE vm i_ge_u(vi a, vi b) { return _mm256_cmpge_epu32_mask(a, b); }
HK_INLINE vm i_lt_u(vi a, vi b) { return _mm256_cmplt_epu32_mask(a, b); }
HK_INLINE vm i_gt_u(vi a, vi b) { return _mm256_cmpgt_epu32_mask(a, b); }
HK_INLINE vm i_eq(vi a, vi b) { return _mm256_cmpeq_epi32_mask(a, b); }
HK_INLINE vi i_maskz_add(vm m, vi a, vi b) { return _mm256_maskz_add_epi32(m, a, b); }
HK_INLINE vi i_mask_add(vi s, vm m, vi a, vi b) { return _mm256_mask_add_epi32(s, m, a, b); }
HK_INLINE vi i_mask_mov(vi s, vm m, vi a) { return _mm256_mask_mov_epi32(s, m, a); }
HK_INLINE vi ld_u8x(const uint8_t *p) { return _mm256_cvtepu8_epi32(_mm_loadl_epi64((const __m128i *)p)); }
HK_INLINE vi ld_s8x(const uint8_t *p) { return _mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)p)); }
HK_INLINE void st_n8(uint8_t *p, vi v) { _mm_storel_epi64((__m128i *)p, _mm256_cvtepi32_epi8(v)); }
HK_INLINE vi ld_u8w(const uint8_t *p) { return _mm256_cvtepu8_epi16(_mm_loadu_si128((const __m128i *)p)); }
HK_INLINE vi ld_s8w(const uint8_t *p) { return _mm256_cvtepi8_epi16(_mm_loadu_si128((const __m128i *)p)); }
HK_INLINE vi w_add(vi a, vi b) { return _mm256_add_epi16(a, b); }
HK_INLINE vi w_widen_lo(vi a) { return _mm256_cvtepi16_epi32(_mm256_castsi256_si128(a)); }
HK_INLINE vi w_widen_hi(vi a) { return _mm256_cvtepi16_epi32(_mm256_extracti128_si256(a, 1)); }
HK_INLINE vi w_and(vi a, vi b) { return _mm256_and_si256(a, b); }
HK_INLINE vi w_slli(vi a, int n) { return _mm256_slli_epi16(a, n); }
HK_INLINE vmw w_ge_u(vi a, vi b) { return _mm256_cmpge_epu16_mask(a, b); }
HK_INLINE vmw w_eq(vi a, vi b) { return _mm256_cmpeq_epi16_mask(a, b); }
HK_INLINE vi w_maskz_add(vmw m, vi a, vi b) { return _mm256_maskz_add_epi16(m, a, b); }
HK_INLINE vi w_mask_add(vi s, vmw m, vi a, vi b) { return _mm256_mask_add_epi16(s, m, a, b); }
HK_INLINE vi w_mask_mov(vi s, vmw m, vi a) { return _mm256_mask_mov_epi16(s, m, a); }
HK_INLINE vi dpbusd(vi acc, vi a_u8, vi b_s8) { return _mm256_dpbusd_epi32(acc, a_u8, b_s8); }
HK_INLINE vf dpbf16(vf acc, vi a, vi b) { return _mm256_dpbf16_ps(acc, (vbh)a, (vbh)b); }
#define NB 32
HK_INLINE vi b_lo8(vi a, vi b) { return _mm256_unpacklo_epi8(a, b); }
HK_INLINE vi b_hi8(vi a, vi b) { return _mm256_unpackhi_epi8(a, b); }
HK_INLINE vi b_lo16(vi a, vi b) { return _mm256_unpacklo_epi16(a, b); }
HK_INLINE vi b_hi16(vi a, vi b) { return _mm256_unpackhi_epi16(a, b); }
HK_INLINE vi b_lo32(vi a, vi b) { return _mm256_unpacklo_epi32(a, b); }
HK_INLINE vi b_hi32(vi a, vi b) { return _mm256_unpackhi_epi32(a, b); }
HK_INLINE vi b_gf_tr(vi data) {
    return _mm256_gf2p8affine_epi64_epi8(_mm256_set1_epi64x(0x8040201008040201LL), data, 0);
}
HK_INLINE void st_lanes(uint8_t *p, long stride, vi v) {
    _mm_storeu_si128((__m128i *)(p + 0 * stride), _mm256_castsi256_si128(v));
    _mm_storeu_si128((__m128i *)(p + 1 * stride), _mm256_extracti128_si256(v, 1));
}
HK_INLINE vf f_fold_u(vf a, int u) {
    if (u <= 4) a = _mm256_add_ps(a, _mm256_shuffle_f32x4(a, a, 0x1));
    if (u <= 2) a = _mm256_add_ps(a, _mm256_permute_ps(a, 0x4E));
    if (u <= 1) a = _mm256_add_ps(a, _mm256_permute_ps(a, 0xB1));
    return a;
}
#else
#error "VW must be 256 or 512"
#endif

#endif
