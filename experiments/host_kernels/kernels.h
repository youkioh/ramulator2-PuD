/* Host kernels of the e2e decode-step host model (stage-1 measurement).
 * Every kernel is width-generic through simd.h. Layouts are documented in
 * README.md ("Kernel definitions"). */
#ifndef HK_KERNELS_H
#define HK_KERNELS_H
#include <math.h>
#include <stddef.h>
#include <stdint.h>

#include "simd.h"

enum { F_E4M3 = 0, F_E5M2 = 1, F_INT8 = 2 };

#define D_HEAD 128

/* ---------------------------------------------------------------- decode */
/* FP8 byte -> FP32 bits (the l0 host decode of replay.decode_table):
 * exponent field 0 -> signed zero, E4M3 S.1111.111 -> NaN, E5M2 exp 31 ->
 * inf/NaN, else the normal value. Branch-free. */
HK_INLINE vf dec_f32(const uint8_t *p, const int fmt) {
    vi x = ld_u8x(p);
    vi m = i_and(x, i_set1(0x7F));
    vi f;
    if (fmt == F_E4M3) {
        vm nz = i_ge_u(m, i_set1(8));
        f = i_maskz_add(nz, i_slli(m, 20), i_set1(120 << 23));
        f = i_mask_mov(f, i_eq(m, i_set1(0x7F)), i_set1(0x7FC00000));
    } else {
        vm nz = i_ge_u(m, i_set1(4));
        vm big = i_ge_u(m, i_set1(0x7C));
        vi c = i_set1(0x38000000);
        f = i_maskz_add(nz, i_slli(m, 21), c);
        f = i_mask_add(f, big, f, c);
    }
    f = i_tern(f, i_slli(x, 24), i_set1((int32_t)0x80000000u), 0xF8); /* f | (x<<24 & sign) */
    return i_asf(f);
}

/* 2*NL FP8 bytes -> 2*NL BF16 words (exact: BF16 has 8 exponent bits). */
HK_INLINE vi dec_bf16w(const uint8_t *p, const int fmt) {
    vi x = ld_u8w(p);
    vi m = w_and(x, i_set1w(0x7F));
    vi r;
    if (fmt == F_E4M3) {
        vmw nz = w_ge_u(m, i_set1w(8));
        r = w_maskz_add(nz, w_slli(m, 4), i_set1w(120 << 7));
        r = w_mask_mov(r, w_eq(m, i_set1w(0x7F)), i_set1w(0x7FC0));
    } else {
        vmw nz = w_ge_u(m, i_set1w(4));
        vmw big = w_ge_u(m, i_set1w(0x7C));
        vi c = i_set1w(112 << 7);
        r = w_maskz_add(nz, w_slli(m, 5), c);
        r = w_mask_add(r, big, r, c);
    }
    return i_tern(r, w_slli(x, 8), i_set1w((int16_t)0x8000), 0xF8);
}

/* ---------------------------------------------------- partial-sum fold */
/* ps layout (native bitline order after ideal transposition, W §7):
 * [tile][chunk][j], tile = u dot products, nchunk = n/d chunk columns.
 * out[tile*u + j] = sum_c decode(ps[tile][c][j]) in FP32. The SIMD sum is
 * reassociated (several accumulators, lane folding). u must divide 8.
 * FP8: bytes -> BF16 words (exact) -> FP32 by interleaving a zero low half
 * (vpunpck[lh]wd), which permutes elements inside each 128-bit lane: the
 * low vector holds elements 8L+w, the high one 8L+4+w (w < 4), so for u <= 4
 * both fold with u, and for u = 8 they hold j = w and j = 4+w.
 * INT8: sign-extend to int16 and add (<= 128 values per lane per segment,
 * |sum| <= 16384, no overflow), widen to int32 per segment, convert once:
 * exact, so equal to the FP32 ascending-order fold (|sum| < 2^24). */
HK_INLINE void acc_tiles(const int fmt, const uint8_t *ps, float *out, int ntiles, int nchunk, int u) {
    const int blk = nchunk * u, nw = blk / (2 * NL);
    const vm um = (vm)((1u << (u < 4 ? u : 4)) - 1u);
    for (int t = 0; t < ntiles; t++) {
        const uint8_t *b = ps + (size_t)t * blk;
        float *o = out + (size_t)t * u;
        if (fmt == F_INT8) {
            vi s32 = i_zero();
            for (int v0 = 0; v0 < nw; v0 += 256) {
                const int v1 = v0 + 256 < nw ? v0 + 256 : nw;
                vi a0 = i_zero(), a1 = i_zero();
                for (int v = v0; v < v1; v += 2) {
                    a0 = w_add(a0, ld_s8w(b + (size_t)(v + 0) * 2 * NL));
                    a1 = w_add(a1, ld_s8w(b + (size_t)(v + 1) * 2 * NL));
                }
                s32 = i_add(s32, i_add(i_add(w_widen_lo(a0), w_widen_hi(a0)), i_add(w_widen_lo(a1), w_widen_hi(a1))));
            }
            f_st_mask(o, (vm)((1u << u) - 1u), f_fold_u(f_from_i(s32), u));
        } else {
            const vi z = i_zero();
            vf l0 = f_zero(), l1 = f_zero(), h0 = f_zero(), h1 = f_zero();
            for (int v = 0; v < nw; v += 2) {
                vi w0 = dec_bf16w(b + (size_t)(v + 0) * 2 * NL, fmt);
                vi w1 = dec_bf16w(b + (size_t)(v + 1) * 2 * NL, fmt);
                l0 = f_add(l0, i_asf(b_lo16(z, w0)));
                h0 = f_add(h0, i_asf(b_hi16(z, w0)));
                l1 = f_add(l1, i_asf(b_lo16(z, w1)));
                h1 = f_add(h1, i_asf(b_hi16(z, w1)));
            }
            vf lo = f_add(l0, l1), hi = f_add(h0, h1);
            if (u <= 4) {
                f_st_mask(o, um, f_fold_u(f_add(lo, hi), u));
            } else {
                f_st_mask(o, um, f_fold_u(lo, 4));
                f_st_mask(o + 4, um, f_fold_u(hi, 4));
            }
        }
    }
}

/* -------------------------------------------------------------- softmax */
HK_INLINE vf exp_neg(vf x) { /* x <= 0; Cody-Waite + degree-6 Taylor + vscalefps */
    vf n = f_rne(f_mul(x, f_set1(1.4426950408889634f)));
    vf r = f_fma(n, f_set1(-0.693145751953125f), x);
    r = f_fma(n, f_set1(-1.4286068203094173e-06f), r);
    vf p = f_set1(1.f / 720.f);
    p = f_fma(p, r, f_set1(1.f / 120.f));
    p = f_fma(p, r, f_set1(1.f / 24.f));
    p = f_fma(p, r, f_set1(1.f / 6.f));
    p = f_fma(p, r, f_set1(0.5f));
    p = f_fma(p, r, f_set1(1.f));
    p = f_fma(p, r, f_set1(1.f));
    return f_scalef(p, n);
}

/* One (instance, query) row: scale by 1/sqrt(128), max, exp, sum, normalise,
 * quantise to the run format (replay.encode_run_format: FP8 nearest of
 * {0, positive normals}, ties to the smaller, saturating; INT8 per-row scale
 * peak/127, round to nearest even). tmp: L floats scratch. Returns the INT8
 * row scale (1 for FP8). */
HK_INLINE float softmax_row(const int fmt, const float *x, uint8_t *o, float *tmp, int L) {
    const float sc = 0.08838834764831845f;
    vf mx = f_set1(-INFINITY);
    for (int i = 0; i < L; i += NL) mx = f_max(mx, f_ld(x + i));
    const float msc = f_hmax(mx) * sc;
    const vf vsc = f_set1(sc), vnm = f_set1(-msc);
    vf sum = f_zero(), em = f_zero();
    for (int i = 0; i < L; i += NL) {
        vf e = exp_neg(f_fma(f_ld(x + i), vsc, vnm));
        f_st(tmp + i, e);
        sum = f_add(sum, e);
        em = f_max(em, e);
    }
    const float inv = 1.f / f_hsum(sum);
    const vf vinv = f_set1(inv);
    float rowscale = 1.f;
    if (fmt == F_INT8) {
        float peak = f_hmax(em) * inv;
        rowscale = peak > 0 ? peak / 127.f : 1.f;
        const vf rq = f_set1(1.f / rowscale);
        for (int i = 0; i < L; i += NL) {
            vi q = i_from_f(f_mul(f_mul(f_ld(tmp + i), vinv), rq));
            st_n8(o + i, i_max(i_min(q, i_set1(127)), i_zero()));
        }
    } else if (fmt == F_E4M3) {
        for (int i = 0; i < L; i += NL) {
            vi b = f_bits(f_mul(f_ld(tmp + i), vinv));
            vi code = i_sub(i_srli(i_add(b, i_set1(0x7FFFF)), 20), i_set1(120 << 3));
            vi small = i_mask_mov(i_zero(), i_gt_u(b, i_set1(0x3C000000)), i_set1(0x08));
            code = i_mask_mov(code, i_lt_u(b, i_set1(0x3C800000)), small);
            st_n8(o + i, i_min(code, i_set1(0x7E)));
        }
    } else {
        for (int i = 0; i < L; i += NL) {
            vi b = f_bits(f_mul(f_ld(tmp + i), vinv));
            vi code = i_sub(i_srli(i_add(b, i_set1(0xFFFFF)), 21), i_set1(112 << 2));
            vi small = i_mask_mov(i_zero(), i_gt_u(b, i_set1(0x38000000)), i_set1(0x04));
            code = i_mask_mov(code, i_lt_u(b, i_set1(0x38800000)), small);
            st_n8(o + i, i_min(code, i_set1(0x7B)));
        }
    }
    return rowscale;
}

/* ------------------------------------------- processor-only dot products */
/* Score INT8 (AVX-512 VNNI vpdpbusd, u8 x s8): qu = Q xor 0x80 (= Q+128 as
 * u8), compensation -128*sum_i K[l][i] computed in-kernel with a ones vector.
 * K blocked: [L/(NL*B)][32 groups of 4 i][B][NL keys][4 bytes] (B = 8/4/2 for
 * G = 1/4/8), so the inner loop reads K strictly sequentially. */
#define UNR _Pragma("GCC unroll 16")
HK_INLINE void bs_i8(const uint8_t *qu, const uint8_t *kb, float *out, int L, const int G, const int B) {
    const vi ones = i_set1(0x01010101);
    for (int blk = 0; blk < L / NL; blk += B) {
        vi acc[8][8], cc[8];
        UNR for (int b = 0; b < B; b++) {
            cc[b] = i_zero();
            UNR for (int g = 0; g < G; g++) acc[g][b] = i_zero();
        }
        const uint8_t *k0 = kb + (size_t)blk * 128 * NL;
        _Pragma("GCC unroll 32") for (int i = 0; i < 32; i++) {
            vi kv[8];
            UNR for (int b = 0; b < B; b++) kv[b] = i_ld(k0 + ((size_t)i * B + b) * NL * 4);
            UNR for (int b = 0; b < B; b++) cc[b] = dpbusd(cc[b], ones, kv[b]);
            UNR for (int g = 0; g < G; g++) {
                vi q = i_set1(*(const int32_t *)(qu + g * 128 + 4 * i));
                UNR for (int b = 0; b < B; b++) acc[g][b] = dpbusd(acc[g][b], q, kv[b]);
            }
        }
        UNR for (int g = 0; g < G; g++) UNR for (int b = 0; b < B; b++)
            f_st(out + (size_t)g * L + (blk + b) * NL, f_from_i(i_sub(acc[g][b], i_slli(cc[b], 7))));
    }
}

/* Context INT8: S u8 (softmax codes 0..127) x V s8, V blocked
 * [128/NL channel blocks][L/4][NL channels][4 bytes]; out = acc * row scale. */
HK_INLINE void bc_i8(const uint8_t *s, const uint8_t *vb, float *out, const float *sscale, int L, const int G,
                     const int CB) {
    for (int cb = 0; cb < D_HEAD / NL; cb += CB) {
        vi acc[8][8];
        UNR for (int g = 0; g < G; g++) UNR for (int c = 0; c < CB; c++) acc[g][c] = i_zero();
        _Pragma("GCC unroll 8") for (int lg = 0; lg < L / 4; lg++) {
            vi vv[8];
            UNR for (int c = 0; c < CB; c++) vv[c] = i_ld(vb + ((size_t)(cb + c) * (L / 4) + lg) * NL * 4);
            UNR for (int g = 0; g < G; g++) {
                vi sb = i_set1(*(const int32_t *)(s + (size_t)g * L + 4 * lg));
                UNR for (int c = 0; c < CB; c++) acc[g][c] = dpbusd(acc[g][c], sb, vv[c]);
            }
        }
        UNR for (int g = 0; g < G; g++) UNR for (int c = 0; c < CB; c++)
            f_st(out + g * D_HEAD + (cb + c) * NL, f_mul(f_from_i(acc[g][c]), f_set1(sscale[g])));
    }
}

/* Score FP8 via BF16 (vdpbf16ps): qbf = Q decoded to BF16 pairs [G][64];
 * K blocked [L/(NL*B)][64 pairs][B][NL keys][2 bytes], decoded in-kernel. */
HK_INLINE void bs_bf(const int fmt, const uint32_t *qbf, const uint8_t *kb, float *out, int L, const int G,
                     const int B) {
    for (int blk = 0; blk < L / NL; blk += B) {
        vf acc[8][8];
        UNR for (int g = 0; g < G; g++) UNR for (int b = 0; b < B; b++) acc[g][b] = f_zero();
        const uint8_t *k0 = kb + (size_t)blk * 128 * NL;
        _Pragma("GCC unroll 8") for (int p = 0; p < 64; p++) {
            vi kw[8];
            UNR for (int b = 0; b < B; b++) kw[b] = dec_bf16w(k0 + ((size_t)p * B + b) * 2 * NL, fmt);
            UNR for (int g = 0; g < G; g++) {
                vi q = i_set1((int32_t)qbf[g * 64 + p]);
                UNR for (int b = 0; b < B; b++) acc[g][b] = dpbf16(acc[g][b], q, kw[b]);
            }
        }
        UNR for (int g = 0; g < G; g++) UNR for (int b = 0; b < B; b++)
            f_st(out + (size_t)g * L + (blk + b) * NL, acc[g][b]);
    }
}

/* Context FP8 via BF16: sbf = S decoded to BF16 pairs [G][L/2]; V blocked
 * [128/NL][L/2 pairs][NL channels][2 bytes]. */
HK_INLINE void bc_bf(const int fmt, const uint32_t *sbf, const uint8_t *vb, float *out, int L, const int G,
                     const int CB) {
    for (int cb = 0; cb < D_HEAD / NL; cb += CB) {
        vf acc[8][8];
        UNR for (int g = 0; g < G; g++) UNR for (int c = 0; c < CB; c++) acc[g][c] = f_zero();
        _Pragma("GCC unroll 8") for (int lp = 0; lp < L / 2; lp++) {
            vi vw[8];
            UNR for (int c = 0; c < CB; c++) vw[c] = dec_bf16w(vb + ((size_t)(cb + c) * (L / 2) + lp) * 2 * NL, fmt);
            UNR for (int g = 0; g < G; g++) {
                vi sb = i_set1((int32_t)sbf[(size_t)g * (L / 2) + lp]);
                UNR for (int c = 0; c < CB; c++) acc[g][c] = dpbf16(acc[g][c], sb, vw[c]);
            }
        }
        UNR for (int g = 0; g < G; g++) UNR for (int c = 0; c < CB; c++)
            f_st(out + g * D_HEAD + (cb + c) * NL, acc[g][c]);
    }
}

/* ------------------------------------------------- vertical -> horizontal */
/* in: [group][plane 0..7][64 B] (8 bit-rows of 512 bitlines, bitline i =
 * byte i/8 bit i%8); out: [group][512 B], byte e = element e (bit p = plane
 * p). 8x8 byte transpose (unpack network) + GFNI 8x8 bit transpose. */
HK_INLINE void tr_v2h(const uint8_t *in, uint8_t *out, size_t ngroups) {
    for (size_t g = 0; g < ngroups; g++) {
        for (int h = 0; h < 64; h += NB) {
            const uint8_t *pp = in + g * 512 + h;
            vi P0 = i_ld(pp + 0 * 64), P1 = i_ld(pp + 1 * 64), P2 = i_ld(pp + 2 * 64), P3 = i_ld(pp + 3 * 64);
            vi P4 = i_ld(pp + 4 * 64), P5 = i_ld(pp + 5 * 64), P6 = i_ld(pp + 6 * 64), P7 = i_ld(pp + 7 * 64);
            vi a0 = b_lo8(P7, P6), a1 = b_hi8(P7, P6), a2 = b_lo8(P5, P4), a3 = b_hi8(P5, P4);
            vi a4 = b_lo8(P3, P2), a5 = b_hi8(P3, P2), a6 = b_lo8(P1, P0), a7 = b_hi8(P1, P0);
            vi c00 = b_lo16(a0, a2), c01 = b_hi16(a0, a2), c10 = b_lo16(a1, a3), c11 = b_hi16(a1, a3);
            vi d00 = b_lo16(a4, a6), d01 = b_hi16(a4, a6), d10 = b_lo16(a5, a7), d11 = b_hi16(a5, a7);
            uint8_t *o = out + g * 512 + 8 * h;
            st_lanes(o + 0, 128, b_gf_tr(b_lo32(c00, d00)));
            st_lanes(o + 16, 128, b_gf_tr(b_hi32(c00, d00)));
            st_lanes(o + 32, 128, b_gf_tr(b_lo32(c01, d01)));
            st_lanes(o + 48, 128, b_gf_tr(b_hi32(c01, d01)));
            st_lanes(o + 64, 128, b_gf_tr(b_lo32(c10, d10)));
            st_lanes(o + 80, 128, b_gf_tr(b_hi32(c10, d10)));
            st_lanes(o + 96, 128, b_gf_tr(b_lo32(c11, d11)));
            st_lanes(o + 112, 128, b_gf_tr(b_hi32(c11, d11)));
        }
    }
}

#endif
