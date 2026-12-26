/*
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Clean-room C11 offline osu!standard replay simulator matching osu!stable
 * ScoreV1 and ScoreV2 rules, with zero external library dependencies.
 */

#ifdef _WIN32
#define _CRT_SECURE_NO_WARNINGS
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <wchar.h>
#endif

#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

#define MAX_MAP_BYTES (32u * 1024u * 1024u)
#define MAX_FRAME_BYTES (64u * 1024u * 1024u)
#define MAX_END_TIME 7200000
#define MAX_REPEATS 9000

/* Legacy Stable mod bits */
enum {
    MOD_NF = 1u << 0,
    MOD_EZ = 1u << 1,
    MOD_HD = 1u << 3,
    MOD_HR = 1u << 4,
    MOD_SD = 1u << 5,
    MOD_DT = 1u << 6,
    MOD_HT = 1u << 8,
    MOD_NC = 1u << 9,
    MOD_FL = 1u << 10,
    MOD_SO = 1u << 12,
    MOD_PF = 1u << 14,
    MOD_V2 = 1u << 29
};

#define ALLOWED_MODS (MOD_NF | MOD_EZ | MOD_HD | MOD_HR | MOD_SD | MOD_DT | \
                      MOD_HT | MOD_NC | MOD_FL | MOD_SO | MOD_PF | MOD_V2)

/* Replay button bits */
enum {
    BTN_M1 = 1u << 0,
    BTN_M2 = 1u << 1,
    BTN_K1 = 1u << 2,
    BTN_K2 = 1u << 3,
    BTN_SMOKE = 1u << 4
};

/* Judgement event codes */
enum {
    HIT_MISS_HP_NO_COMBO = -524288,
    HIT_MISS_HP_ONLY = -262144,
    HIT_MISS = -131072,
    HIT_IGNORE = 0,
    HIT_ADD_MU = 1,
    HIT_ADD_KATU = 2,
    HIT_ADD_GEKI = 4,
    HIT_SLIDER_TICK = 8,
    HIT_SLIDER_REPEAT = 64,
    HIT_SLIDER_END = 128,
    HIT_50 = 256,
    HIT_100 = 512,
    HIT_300 = 1024,
    HIT_SPINNER_SPIN = 4096,
    HIT_SPINNER_POINTS = 8192,
    HIT_SPINNER_BONUS = 16384
};

/* =========================================================================
 * Minimal RFC 1321 MD5 (for raw .osu verification)
 * ========================================================================= */

typedef struct {
    uint32_t state[4];
    uint64_t bitcount;
    uint8_t buffer[64];
} Md5Ctx;

static uint32_t md5_rotl(uint32_t x, uint32_t n) {
    return (x << n) | (x >> (32u - n));
}

static void md5_transform(uint32_t state[4], const uint8_t block[64]) {
    static const uint32_t k[64] = {
        0xd76aa478u, 0xe8c7b756u, 0x242070dbu, 0xc1bdceeeu,
        0xf57c0fafu, 0x4787c62au, 0xa8304613u, 0xfd469501u,
        0x698098d8u, 0x8b44f7afu, 0xffff5bb1u, 0x895cd7beu,
        0x6b901122u, 0xfd987193u, 0xa679438eu, 0x49b40821u,
        0xf61e2562u, 0xc040b340u, 0x265e5a51u, 0xe9b6c7aau,
        0xd62f105du, 0x02441453u, 0xd8a1e681u, 0xe7d3fbc8u,
        0x21e1cde6u, 0xc33707d6u, 0xf4d50d87u, 0x455a14edu,
        0xa9e3e905u, 0xfcefa3f8u, 0x676f02d9u, 0x8d2a4c8au,
        0xfffa3942u, 0x8771f681u, 0x6d9d6122u, 0xfde5380cu,
        0xa4beea44u, 0x4bdecfa9u, 0xf6bb4b60u, 0xbebfbc70u,
        0x289b7ec6u, 0xeaa127fau, 0xd4ef3085u, 0x04881d05u,
        0xd9d4d039u, 0xe6db99e5u, 0x1fa27cf8u, 0xc4ac5665u,
        0xf4292244u, 0x432aff97u, 0xab9423a7u, 0xfc93a039u,
        0x655b59c3u, 0x8f0ccc92u, 0xffeff47du, 0x85845dd1u,
        0x6fa87e4fu, 0xfe2ce6e0u, 0xa3014314u, 0x4e0811a1u,
        0xf7537e82u, 0xbd3af235u, 0x2ad7d2bbu, 0xeb86d391u
    };
    static const uint32_t s[64] = {
        7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
        5,  9, 14, 20, 5,  9, 14, 20, 5,  9, 14, 20, 5,  9, 14, 20,
        4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
        6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21
    };

    uint32_t w[16];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)block[i * 4]) |
               ((uint32_t)block[i * 4 + 1] << 8) |
               ((uint32_t)block[i * 4 + 2] << 16) |
               ((uint32_t)block[i * 4 + 3] << 24);
    }

    uint32_t a = state[0], b = state[1], c = state[2], d = state[3];
    for (uint32_t i = 0; i < 64; i++) {
        uint32_t f, g;
        if (i < 16) {
            f = (b & c) | ((~b) & d);
            g = i;
        } else if (i < 32) {
            f = (d & b) | ((~d) & c);
            g = (5u * i + 1u) % 16u;
        } else if (i < 48) {
            f = b ^ c ^ d;
            g = (3u * i + 5u) % 16u;
        } else {
            f = c ^ (b | (~d));
            g = (7u * i) % 16u;
        }
        uint32_t tmp = d;
        d = c;
        c = b;
        b = b + md5_rotl(a + f + k[i] + w[g], s[i]);
        a = tmp;
    }

    state[0] += a;
    state[1] += b;
    state[2] += c;
    state[3] += d;
}

static void md5_init(Md5Ctx *ctx) {
    ctx->state[0] = 0x67452301u;
    ctx->state[1] = 0xefcdab89u;
    ctx->state[2] = 0x98badcfeu;
    ctx->state[3] = 0x10325476u;
    ctx->bitcount = 0;
}

static void md5_update(Md5Ctx *ctx, const uint8_t *data, size_t len) {
    size_t idx = (size_t)((ctx->bitcount >> 3) & 63u);
    ctx->bitcount += (uint64_t)len << 3;
    size_t part = 64u - idx;
    size_t i = 0;
    if (len >= part) {
        memcpy(ctx->buffer + idx, data, part);
        md5_transform(ctx->state, ctx->buffer);
        for (i = part; i + 64u <= len; i += 64u) {
            md5_transform(ctx->state, data + i);
        }
        idx = 0;
    }
    memcpy(ctx->buffer + idx, data + i, len - i);
}

static void md5_hex(const uint8_t *data, size_t len, char out[33]) {
    Md5Ctx ctx;
    md5_init(&ctx);
    md5_update(&ctx, data, len);

    uint8_t bits[8];
    for (int i = 0; i < 8; i++) {
        bits[i] = (uint8_t)((ctx.bitcount >> (i * 8)) & 0xffu);
    }
    size_t idx = (size_t)((ctx.bitcount >> 3) & 63u);
    size_t pad = (idx < 56u) ? (56u - idx) : (120u - idx);
    static const uint8_t zeros[64] = { 0x80 };
    md5_update(&ctx, zeros, pad);
    md5_update(&ctx, bits, 8);

    uint8_t digest[16];
    for (int i = 0; i < 4; i++) {
        digest[i * 4] = (uint8_t)(ctx.state[i] & 0xffu);
        digest[i * 4 + 1] = (uint8_t)((ctx.state[i] >> 8) & 0xffu);
        digest[i * 4 + 2] = (uint8_t)((ctx.state[i] >> 16) & 0xffu);
        digest[i * 4 + 3] = (uint8_t)((ctx.state[i] >> 24) & 0xffu);
    }
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 16; i++) {
        out[i * 2] = hex[(digest[i] >> 4) & 0xf];
        out[i * 2 + 1] = hex[digest[i] & 0xf];
    }
    out[32] = '\0';
}

/* =========================================================================
 * Geometry & Math Helpers
 * ========================================================================= */

typedef struct {
    float x;
    float y;
} Vec2f;

typedef struct {
    Vec2f p1;
    Vec2f p2;
    float rho;
    bool straight;
    bool force_end;
} LineSeg;

typedef struct {
    Vec2f start;
    Vec2f end;
    int t1;
    int t2;
} BallMove;

static float clampf(float v, float lo, float hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static double clampd(double v, double lo, double hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static float vec_dist_sq(Vec2f a, Vec2f b) {
    float dx = a.x - b.x;
    float dy = a.y - b.y;
    return dx * dx + dy * dy;
}

static float vec_dist(Vec2f a, Vec2f b) {
    return sqrtf(vec_dist_sq(a, b));
}

static bool vec_eq(Vec2f a, Vec2f b) {
    return a.x == b.x && a.y == b.y;
}

static double apply_mods_to_time(double t, uint32_t mods) {
    if (mods & MOD_DT) return t / 1.5;
    if (mods & MOD_HT) return t / 0.75;
    return t;
}

static double apply_mods_to_diff(double d, double hr_factor, uint32_t mods) {
    if (mods & MOD_EZ) d = fmax(0.0, d / 2.0);
    if (mods & MOD_HR) d = fmin(10.0, d * hr_factor);
    return d;
}

static double map_diff_range(double d, double min_v, double mid_v, double max_v, uint32_t mods) {
    d = apply_mods_to_diff(d, 1.4, mods);
    if (d > 5.0) return mid_v + (max_v - mid_v) * (d - 5.0) / 5.0;
    if (d < 5.0) return mid_v - (mid_v - min_v) * (5.0 - d) / 5.0;
    return mid_v;
}

static double adjust_diff(double d, uint32_t mods) {
    return (apply_mods_to_diff(d, 1.3, mods) - 5.0) / 5.0;
}

/* =========================================================================
 * Dynamic Array Helpers
 * ========================================================================= */

static void *xmalloc(size_t n) {
    void *p = malloc(n ? n : 1);
    if (!p) {
        fprintf(stderr, "out of memory\n");
        exit(1);
    }
    return p;
}

static void *xrealloc(void *ptr, size_t n) {
    void *p = realloc(ptr, n ? n : 1);
    if (!p) {
        fprintf(stderr, "out of memory\n");
        exit(1);
    }
    return p;
}

typedef struct {
    Vec2f *items;
    size_t count;
    size_t cap;
} Vec2List;

static void vec2_push(Vec2List *list, Vec2f v) {
    if (list->count == list->cap) {
        list->cap = list->cap ? list->cap * 2 : 16;
        list->items = (Vec2f *)xrealloc(list->items, list->cap * sizeof(Vec2f));
    }
    list->items[list->count++] = v;
}

typedef struct {
    LineSeg *items;
    size_t count;
    size_t cap;
} LineList;

static void line_push(LineList *list, Vec2f p1, Vec2f p2, bool straight) {
    if (list->count == list->cap) {
        list->cap = list->cap ? list->cap * 2 : 32;
        list->items = (LineSeg *)xrealloc(list->items, list->cap * sizeof(LineSeg));
    }
    LineSeg seg;
    seg.p1 = p1;
    seg.p2 = p2;
    seg.rho = vec_dist(p1, p2);
    seg.straight = straight;
    seg.force_end = false;
    list->items[list->count++] = seg;
}

/* =========================================================================
 * Beatmap & HitObject Data Structures
 * ========================================================================= */

typedef struct {
    double offset;
    double beat_length;
    bool timing_change;
} TimingPoint;

typedef struct {
    int start_time;
    int end_time;
} BreakPeriod;

typedef enum {
    OBJ_CIRCLE = 1,
    OBJ_SLIDER = 2,
    OBJ_SPINNER = 3
} ObjKind;

typedef struct {
    ObjKind kind;
    int start_time;
    int end_time;
    bool new_combo;
    bool last_in_combo;
    int stack_count;

    Vec2f base_pos;
    Vec2f pos;
    Vec2f pos2;
    Vec2f end_pos;

    /* Gameplay state */
    bool is_hit;
    int hit_value;
    int head_hit_value;
    bool head_is_hit;

    /* Slider fields */
    char curve_type;
    Vec2f *ctrl_pts;
    size_t ctrl_count;
    int segment_count;
    double spatial_length;
    double velocity;

    BallMove *moves;
    size_t move_count;
    int *ticks;
    size_t tick_count;
    int ticks_per_span;
    int *repeat_points;
    size_t repeat_count;

    int ticks_hit;
    int ticks_missed;
    bool is_sliding;
    int init_time;
    uint32_t down_button;

    /* Spinner fields */
    int rotation_req;
    double max_accel;
    double velocity_current;
    double velocity_theoretical;
    float float_rotation_count;
    int last_rotation_count;
    int scoring_rotation_count;
    bool has_last_angle;
    double last_angle;
    int zero_count;
    double total_score_frame_variance;
} HitObject;

typedef struct {
    int version;
    int mode;
    float stack_leniency;
    float hp;
    float cs;
    float od;
    float ar;
    bool has_ar;
    double slider_multiplier;
    double slider_tick_rate;

    int header_first_time;
    bool has_header_first;
    int header_last_time;
    int header_break_total;
    int drain_length_sec;

    BreakPeriod *breaks;
    size_t break_count;
    size_t break_cap;

    TimingPoint *timing;
    size_t timing_count;
    size_t timing_cap;

    HitObject *objects;
    size_t obj_count;
    size_t obj_cap;
    int spinner_count;

    /* Calculated difficulty properties */
    double slider_scoring_dist;
    double spinner_rot_ratio;
    int hw300;
    int hw100;
    int hw50;
    int preempt;
    float radius;
    float stack_offset;
} Beatmap;

static void map_free(Beatmap *m) {
    for (size_t i = 0; i < m->obj_count; i++) {
        free(m->objects[i].ctrl_pts);
        free(m->objects[i].moves);
        free(m->objects[i].ticks);
        free(m->objects[i].repeat_points);
    }
    free(m->objects);
    free(m->timing);
    free(m->breaks);
}

static char *trim_ws(char *s) {
    while (*s && (unsigned char)*s <= ' ') s++;
    size_t len = strlen(s);
    while (len > 0 && (unsigned char)s[len - 1] <= ' ') s[--len] = '\0';
    return s;
}

static int split_char(char *s, char delim, char **out, int max_out) {
    int count = 0;
    char *p = s;
    for (;;) {
        if (count < max_out) {
            out[count++] = p;
        }
        char *q = strchr(p, delim);
        if (!q) break;
        *q = '\0';
        p = q + 1;
    }
    return count;
}

static bool parse_double_strict(const char *s, double *out) {
    while (*s && isspace((unsigned char)*s)) s++;
    if (!*s) return false;
    char *end = NULL;
    errno = 0;
    double v = strtod(s, &end);
    if (end == s || !isfinite(v)) return false;
    *out = v;
    return true;
}

static float parse_float_or(const char *s, float fallback) {
    double v;
    return parse_double_strict(s, &v) ? (float)v : fallback;
}

static double parse_double_or(const char *s, double fallback) {
    double v;
    return parse_double_strict(s, &v) ? v : fallback;
}

static int parse_int_or(const char *s, int fallback) {
    while (*s && isspace((unsigned char)*s)) s++;
    if (!*s) return fallback;
    char *end = NULL;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (end == s || errno == ERANGE) return fallback;
    if (v > INT_MAX) return INT_MAX;
    if (v < INT_MIN) return INT_MIN;
    return (int)v;
}

static void add_timing(Beatmap *m, TimingPoint tp) {
    if (m->timing_count == m->timing_cap) {
        m->timing_cap = m->timing_cap ? m->timing_cap * 2 : 32;
        m->timing = (TimingPoint *)xrealloc(m->timing, m->timing_cap * sizeof(TimingPoint));
    }
    m->timing[m->timing_count++] = tp;
}

static void add_break(Beatmap *m, BreakPeriod br) {
    if (m->break_count == m->break_cap) {
        m->break_cap = m->break_cap ? m->break_cap * 2 : 16;
        m->breaks = (BreakPeriod *)xrealloc(m->breaks, m->break_cap * sizeof(BreakPeriod));
    }
    m->breaks[m->break_count++] = br;
}

static void insert_object_ordered(Beatmap *m, HitObject obj) {
    if (m->obj_count == m->obj_cap) {
        m->obj_cap = m->obj_cap ? m->obj_cap * 2 : 256;
        m->objects = (HitObject *)xrealloc(m->objects, m->obj_cap * sizeof(HitObject));
    }
    /* Match HitObjectManager.Add: insert after any existing object with StartTime <= obj.start_time */
    size_t pos = m->obj_count;
    if (pos > 0 && m->objects[pos - 1].start_time > obj.start_time) {
        size_t lo = 0, hi = pos;
        while (lo < hi) {
            size_t mid = lo + (hi - lo) / 2;
            if (m->objects[mid].start_time <= obj.start_time) {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        pos = lo;
        memmove(&m->objects[pos + 1], &m->objects[pos], (m->obj_count - pos) * sizeof(HitObject));
    }
    m->objects[pos] = obj;
    m->obj_count++;
}

static void sort_timing_points(Beatmap *m) {
    /* Stable insertion sort: by offset ascending, timing_change=true before false */
    for (size_t i = 1; i < m->timing_count; i++) {
        TimingPoint key = m->timing[i];
        size_t j = i;
        while (j > 0) {
            TimingPoint prev = m->timing[j - 1];
            bool greater = false;
            if (prev.offset > key.offset) {
                greater = true;
            } else if (prev.offset == key.offset && !prev.timing_change && key.timing_change) {
                greater = true;
            }
            if (!greater) break;
            m->timing[j] = prev;
            j--;
        }
        m->timing[j] = key;
    }
}

static void sort_breaks(Beatmap *m) {
    for (size_t i = 1; i < m->break_count; i++) {
        BreakPeriod key = m->breaks[i];
        size_t j = i;
        while (j > 0 && m->breaks[j - 1].start_time > key.start_time) {
            m->breaks[j] = m->breaks[j - 1];
            j--;
        }
        m->breaks[j] = key;
    }
}

static double timing_beat_length_at(const Beatmap *m, double time, bool allow_mult) {
    if (m->timing_count == 0) return 0.0;
    size_t uninh = 0, inh = 0;
    for (size_t i = 0; i < m->timing_count; i++) {
        if ((double)(int)m->timing[i].offset <= time) {
            if (m->timing[i].timing_change) {
                uninh = i;
            } else {
                inh = i;
            }
        }
    }
    double mult = 1.0;
    if (allow_mult && inh > uninh && m->timing[inh].beat_length < 0.0) {
        mult = (double)(clampf((float)(-m->timing[inh].beat_length), 10.0f, 1000.0f) / 100.0f);
    }
    return m->timing[uninh].beat_length * mult;
}

static float timing_bpm_mult_at(const Beatmap *m, double time) {
    if (m->timing_count == 0) return 1.0f;
    const TimingPoint *found = NULL;
    for (size_t i = 0; i < m->timing_count; i++) {
        if (m->timing[i].offset <= time) {
            found = &m->timing[i];
        }
    }
    if (!found) found = &m->timing[0];
    if (found->beat_length >= 0.0) return 1.0f;
    return clampf((float)(-found->beat_length), 10.0f, 1000.0f) / 100.0f;
}

static double slider_velocity_at(const Beatmap *m, int time) {
    double bl = timing_beat_length_at(m, (double)time, true);
    if (bl > 0.0) {
        return m->slider_scoring_dist * m->slider_tick_rate * (1000.0 / bl);
    }
    return m->slider_scoring_dist * m->slider_tick_rate;
}

static bool parse_beatmap(char *buf, uint32_t mods, Beatmap *m, char *err, size_t err_sz) {
    memset(m, 0, sizeof(*m));
    m->version = 14;
    m->stack_leniency = 0.7f;
    m->hp = 5.0f;
    m->cs = 5.0f;
    m->od = 5.0f;
    m->ar = 5.0f;
    m->slider_multiplier = 1.4;
    m->slider_tick_rate = 1.0;

    bool hr = (mods & MOD_HR) != 0;
    enum {
        SEC_NONE = 0,
        SEC_GENERAL,
        SEC_DIFF,
        SEC_EVENTS,
        SEC_TIMING,
        SEC_OBJECTS
    } section = SEC_NONE;

    /* Skip UTF-8 BOM */
    char *cursor = buf;
    if ((unsigned char)cursor[0] == 0xef && (unsigned char)cursor[1] == 0xbb && (unsigned char)cursor[2] == 0xbf) {
        cursor += 3;
    }

    bool first_line = true;
    while (*cursor) {
        char *line = cursor;
        char *nl = strchr(cursor, '\n');
        if (nl) {
            *nl = '\0';
            cursor = nl + 1;
        } else {
            cursor += strlen(cursor);
        }
        size_t len = strlen(line);
        if (len > 0 && line[len - 1] == '\r') {
            line[len - 1] = '\0';
        }
        if (first_line) {
            first_line = false;
            const char *vtag = strstr(line, "osu file format v");
            if (vtag) {
                m->version = parse_int_or(vtag + 17, 14);
            }
        }
        if (line[0] == '\0' || line[0] == ' ' || line[0] == '_' || (line[0] == '/' && line[1] == '/')) {
            continue;
        }
        char *t = trim_ws(line);
        if (*t == '\0') continue;
        if (t[0] == '[') {
            if (strcmp(t, "[General]") == 0) section = SEC_GENERAL;
            else if (strcmp(t, "[Difficulty]") == 0) section = SEC_DIFF;
            else if (strcmp(t, "[Events]") == 0) section = SEC_EVENTS;
            else if (strcmp(t, "[TimingPoints]") == 0) section = SEC_TIMING;
            else if (strcmp(t, "[HitObjects]") == 0) section = SEC_OBJECTS;
            else section = SEC_NONE;
            continue;
        }

        if (section == SEC_GENERAL || section == SEC_DIFF) {
            char *colon = strchr(t, ':');
            if (!colon) continue;
            *colon = '\0';
            char *key = trim_ws(t);
            char *val = trim_ws(colon + 1);
            if (section == SEC_GENERAL) {
                if (strcmp(key, "Mode") == 0) {
                    m->mode = parse_int_or(val, 0);
                } else if (strcmp(key, "StackLeniency") == 0) {
                    m->stack_leniency = clampf(parse_float_or(val, 0.7f), 0.0f, 1.0f);
                }
            } else {
                if (strcmp(key, "HPDrainRate") == 0) {
                    m->hp = (m->version >= 13) ? clampf(parse_float_or(val, 5.0f), 0.0f, 10.0f)
                                               : (float)clampd(parse_double_or(val, 5.0), 0.0, 10.0);
                } else if (strcmp(key, "CircleSize") == 0) {
                    m->cs = clampf(parse_float_or(val, 5.0f), 0.0f, 10.0f);
                } else if (strcmp(key, "OverallDifficulty") == 0) {
                    m->od = clampf(parse_float_or(val, 5.0f), 0.0f, 10.0);
                } else if (strcmp(key, "ApproachRate") == 0) {
                    m->ar = clampf(parse_float_or(val, 5.0f), 0.0f, 10.0f);
                    m->has_ar = true;
                } else if (strcmp(key, "SliderMultiplier") == 0) {
                    m->slider_multiplier = clampd(parse_double_or(val, 1.4), 0.4, 3.6);
                } else if (strcmp(key, "SliderTickRate") == 0) {
                    m->slider_tick_rate = clampd(parse_double_or(val, 1.0), 0.5, 8.0);
                }
            }
        } else if (section == SEC_EVENTS) {
            char *cols[8];
            int nc = split_char(t, ',', cols, 8);
            if (nc >= 3 && (strcmp(cols[0], "2") == 0 || strcmp(cols[0], "Break") == 0)) {
                int s = parse_int_or(cols[1], 0);
                int e = parse_int_or(cols[2], 0);
                if (strcmp(cols[0], "2") == 0) {
                    m->header_break_total += e - s;
                }
                if (e - s >= 650) {
                    BreakPeriod br = { s, e };
                    add_break(m, br);
                }
            }
        } else if (section == SEC_TIMING) {
            char *cols[10];
            int nc = split_char(t, ',', cols, 10);
            if (nc < 2) continue;
            double offset = 0.0, bl = 0.0;
            if (!parse_double_strict(cols[0], &offset) || !parse_double_strict(cols[1], &bl)) {
                snprintf(err, err_sz, "invalid timing point");
                return false;
            }
            bool tc = (nc <= 6) || (trim_ws(cols[6])[0] == '1');
            if (!tc && bl >= 0.0) bl = -100.0;
            if (bl == 0.0) continue;
            TimingPoint tp = { offset, bl, tc };
            add_timing(m, tp);
        } else if (section == SEC_OBJECTS) {
            char *cols[12];
            int nc = split_char(t, ',', cols, 12);
            if (nc < 5) continue;

            double x_raw = clampd(parse_double_or(cols[0], 0.0), 0.0, 512.0);
            double y_raw = clampd(parse_double_or(cols[1], 0.0), 0.0, 512.0);
            int xi = (int)x_raw;
            int yi = (int)y_raw;
            if (hr) yi = 384 - yi;
            int st = (int)parse_double_or(cols[2], 0.0);
            int raw_type = parse_int_or(cols[3], 0);
            bool new_combo = (raw_type & 4) != 0;

            if (!m->has_header_first) {
                m->header_first_time = st;
                m->has_header_first = true;
            }
            m->header_last_time = st;

            HitObject obj;
            memset(&obj, 0, sizeof(obj));
            obj.start_time = st;
            obj.end_time = st;
            obj.new_combo = new_combo;
            obj.base_pos = (Vec2f){ (float)xi, (float)yi };
            obj.pos = obj.base_pos;
            obj.pos2 = obj.base_pos;
            obj.end_pos = obj.base_pos;

            if (raw_type & 1) {
                obj.kind = OBJ_CIRCLE;
                insert_object_ordered(m, obj);
            } else if (raw_type & 2) {
                if (nc < 8) {
                    snprintf(err, err_sz, "invalid slider definition");
                    return false;
                }
                obj.kind = OBJ_SLIDER;
                obj.curve_type = 'C';
                Vec2List pts = { 0 };
                char *pt_toks_stack[64];
                int cap_toks = 64;
                char **pt_toks = pt_toks_stack;
                /* Count '|' first to avoid truncating long sliders */
                int n_pipes = 1;
                for (const char *q = cols[5]; *q; q++) {
                    if (*q == '|') n_pipes++;
                }
                if (n_pipes > cap_toks) {
                    pt_toks = (char **)xmalloc((size_t)n_pipes * sizeof(char *));
                }
                int nt = split_char(cols[5], '|', pt_toks, n_pipes);
                for (int i = 0; i < nt; i++) {
                    char *tok = pt_toks[i];
                    if (tok[0] != '\0' && tok[1] == '\0') {
                        if (tok[0] == 'C' || tok[0] == 'B' || tok[0] == 'L' || tok[0] == 'P') {
                            obj.curve_type = tok[0];
                        }
                    } else {
                        char *col = strchr(tok, ':');
                        if (!col) continue;
                        *col = '\0';
                        int px = (int)parse_double_or(tok, 0.0);
                        int py = (int)(hr ? (384.0 - parse_double_or(col + 1, 0.0)) : parse_double_or(col + 1, 0.0));
                        vec2_push(&pts, (Vec2f){ (float)px, (float)py });
                    }
                }
                if (pt_toks != pt_toks_stack) free(pt_toks);

                /* Ensure curve points start at object position */
                if (pts.count == 0) {
                    vec2_push(&pts, obj.base_pos);
                } else if (!vec_eq(pts.items[0], obj.base_pos)) {
                    vec2_push(&pts, (Vec2f){ 0, 0 });
                    memmove(&pts.items[1], &pts.items[0], (pts.count - 1) * sizeof(Vec2f));
                    pts.items[0] = obj.base_pos;
                }
                obj.ctrl_pts = pts.items;
                obj.ctrl_count = pts.count;
                int segs = parse_int_or(cols[6], 1);
                if (segs > MAX_REPEATS) {
                    free(obj.ctrl_pts);
                    snprintf(err, err_sz, "slider exceeds maximum repeats");
                    return false;
                }
                obj.segment_count = segs > 1 ? segs : 1;
                obj.spatial_length = parse_double_or(cols[7], 0.0);
                if (obj.spatial_length < 0.0) obj.spatial_length = 0.0;
                insert_object_ordered(m, obj);
            } else if (raw_type & 8) {
                if (nc < 6) {
                    snprintf(err, err_sz, "invalid spinner definition");
                    return false;
                }
                obj.kind = OBJ_SPINNER;
                obj.base_pos = (Vec2f){ 256.0f, 192.0f };
                obj.pos = obj.base_pos;
                obj.pos2 = obj.base_pos;
                obj.end_pos = obj.base_pos;
                int et = (int)parse_double_or(cols[5], (double)st);
                obj.end_time = et > st ? et : st;
                m->spinner_count++;
                insert_object_ordered(m, obj);
            }
        }
    }

    if (m->mode != 0) {
        snprintf(err, err_sz, "only osu!standard beatmaps are supported");
        return false;
    }
    if (!m->has_ar) {
        m->ar = m->od;
    }
    if (m->obj_count == 0) {
        snprintf(err, err_sz, "beatmap has no hit objects");
        return false;
    }

    m->drain_length_sec = (m->header_last_time - m->header_first_time - m->header_break_total) / 1000;
    sort_timing_points(m);
    sort_breaks(m);

    /* Apply HitObjectManager.Sort combo flags */
    size_t br_idx = 0;
    bool force_new = false;
    for (size_t i = 0; i < m->obj_count; i++) {
        HitObject *o = &m->objects[i];
        while (br_idx < m->break_count && m->breaks[br_idx].end_time < o->start_time) {
            br_idx++;
            o->new_combo = true;
        }
        if (o->kind == OBJ_SPINNER) {
            if (m->version <= 8 || o->new_combo) {
                force_new = true;
            }
        } else if (force_new || o->new_combo || i == 0) {
            o->new_combo = true;
            force_new = false;
        }
    }
    for (size_t i = 0; i < m->obj_count; i++) {
        m->objects[i].last_in_combo = (i == m->obj_count - 1) || m->objects[i + 1].new_combo;
    }

    /* Difficulty values */
    m->slider_scoring_dist = 100.0 * m->slider_multiplier / m->slider_tick_rate;
    m->spinner_rot_ratio = map_diff_range((double)m->od, 3.0, 5.0, 7.5, mods);
    m->hw50 = (int)map_diff_range((double)m->od, 200.0, 150.0, 100.0, mods);
    m->hw100 = (int)map_diff_range((double)m->od, 140.0, 100.0, 60.0, mods);
    m->hw300 = (int)map_diff_range((double)m->od, 80.0, 50.0, 20.0, mods);
    m->preempt = (int)map_diff_range((double)m->ar, 1800.0, 1200.0, 450.0, mods);
    float display_size = (float)(64.0 * (1.0 - (double)0.699999988079071 * adjust_diff((double)m->cs, mods)));
    m->radius = display_size / 2.0f * 1.00041f;
    m->stack_offset = m->radius / 10.0f;

    return true;
}

/* =========================================================================
 * Slider Curve Approximators & Stacking
 * ========================================================================= */

static float catmull_rom_f(float v1, float v2, float v3, float v4, float t) {
    float t2 = t * t;
    float t3 = t * t2;
    return 0.5f * (2.0f * v2 + (-v1 + v3) * t +
                   (2.0f * v1 - 5.0f * v2 + 4.0f * v3 - v4) * t2 +
                   (-v1 + 3.0f * v2 - 3.0f * v3 + v4) * t3);
}

static void bezier_subdivide(const Vec2f *cp, size_t n, Vec2f *buf, Vec2f *left, Vec2f *right) {
    for (size_t i = 0; i < n; i++) buf[i] = cp[i];
    for (size_t j = 0; j < n; j++) {
        left[j] = buf[0];
        right[n - j - 1] = buf[n - j - 1];
        for (size_t k = 0; k < n - j - 1; k++) {
            buf[k].x = (buf[k].x + buf[k + 1].x) * 0.5f;
            buf[k].y = (buf[k].y + buf[k + 1].y) * 0.5f;
        }
    }
}

static bool bezier_is_flat(const Vec2f *cp, size_t n) {
    for (size_t i = 1; i + 1 < n; i++) {
        float dx = cp[i - 1].x - 2.0f * cp[i].x + cp[i + 1].x;
        float dy = cp[i - 1].y - 2.0f * cp[i].y + cp[i + 1].y;
        if (dx * dx + dy * dy > 0.25f) return false;
    }
    return true;
}

static void bezier_approx(const Vec2f *ctrl, size_t n, Vec2List *out) {
    if (n == 0) return;
    if (n == 1) {
        vec2_push(out, ctrl[0]);
        return;
    }

    size_t stack_cap = 32;
    Vec2f **stack = (Vec2f **)xmalloc(stack_cap * sizeof(Vec2f *));
    size_t stack_len = 0;

    Vec2f **pool = (Vec2f **)xmalloc(stack_cap * sizeof(Vec2f *));
    size_t pool_cap = stack_cap;
    size_t pool_len = 0;

    Vec2f *buf1 = (Vec2f *)xmalloc(n * sizeof(Vec2f));
    Vec2f *buf2 = (Vec2f *)xmalloc((n * 2 - 1) * sizeof(Vec2f));
    Vec2f *tmp_r = (Vec2f *)xmalloc(n * sizeof(Vec2f));

    Vec2f *initial = (Vec2f *)xmalloc(n * sizeof(Vec2f));
    memcpy(initial, ctrl, n * sizeof(Vec2f));
    stack[stack_len++] = initial;

    int guard = 0;
    while (stack_len > 0 && guard < 200000) {
        guard++;
        Vec2f *cur = stack[--stack_len];
        if (bezier_is_flat(cur, n)) {
            bezier_subdivide(cur, n, buf1, buf2, tmp_r);
            for (size_t i = 0; i + 1 < n; i++) {
                buf2[n + i] = tmp_r[i + 1];
            }
            vec2_push(out, cur[0]);
            for (size_t j = 1; j + 1 < n; j++) {
                size_t idx = 2 * j;
                Vec2f pt;
                pt.x = 0.25f * (buf2[idx - 1].x + 2.0f * buf2[idx].x + buf2[idx + 1].x);
                pt.y = 0.25f * (buf2[idx - 1].y + 2.0f * buf2[idx].y + buf2[idx + 1].y);
                vec2_push(out, pt);
            }
            if (pool_len == pool_cap) {
                pool_cap *= 2;
                pool = (Vec2f **)xrealloc(pool, pool_cap * sizeof(Vec2f *));
            }
            pool[pool_len++] = cur;
        } else {
            Vec2f *right;
            if (pool_len > 0) {
                right = pool[--pool_len];
            } else {
                right = (Vec2f *)xmalloc(n * sizeof(Vec2f));
            }
            bezier_subdivide(cur, n, buf1, buf2, right);
            memcpy(cur, buf2, n * sizeof(Vec2f));
            if (stack_len + 2 > stack_cap) {
                stack_cap *= 2;
                stack = (Vec2f **)xrealloc(stack, stack_cap * sizeof(Vec2f *));
            }
            stack[stack_len++] = right;
            stack[stack_len++] = cur;
        }
    }
    vec2_push(out, ctrl[n - 1]);

    for (size_t i = 0; i < stack_len; i++) free(stack[i]);
    for (size_t i = 0; i < pool_len; i++) free(pool[i]);
    free(stack);
    free(pool);
    free(buf1);
    free(buf2);
    free(tmp_r);
}

static void bezier_legacy_wrong(const Vec2f *ctrl, size_t n, Vec2List *out) {
    Vec2f *work = (Vec2f *)xmalloc(n * sizeof(Vec2f));
    size_t steps = 50 * n;
    for (size_t i = 0; i < steps; i++) {
        memcpy(work, ctrl, n * sizeof(Vec2f));
        float t = (float)i / (float)steps;
        for (size_t k = 0; k < n; k++) {
            for (size_t l = 0; l + k + 1 < n; l++) {
                work[l].x += (work[l + 1].x - work[l].x) * t;
                work[l].y += (work[l + 1].y - work[l].y) * t;
            }
        }
        vec2_push(out, work[0]);
    }
    free(work);
}

static void append_bezier_subcurve(const Vec2f *pts, size_t n, int bm_version, LineList *lines) {
    if (n == 0) return;
    if (bm_version > 8 && n == 2) {
        line_push(lines, pts[0], pts[1], true);
        lines->items[lines->count - 1].force_end = true;
        return;
    }
    Vec2List out = { 0 };
    if (bm_version > 8 && bm_version < 10) {
        bezier_legacy_wrong(pts, n, &out);
    } else {
        bezier_approx(pts, n, &out);
    }
    for (size_t i = 1; i < out.count; i++) {
        line_push(lines, out.items[i - 1], out.items[i], false);
    }
    if (lines->count > 0) {
        lines->items[lines->count - 1].force_end = true;
    }
    free(out.items);
}

static bool build_slider_geometry(Beatmap *m, HitObject *o) {
    o->velocity = slider_velocity_at(m, o->start_time);
    LineList lines = { 0 };
    char ctype = o->curve_type;

    if (ctype == 'P') {
        if (o->ctrl_count > 3) {
            ctype = 'B';
        } else if (o->ctrl_count < 3) {
            ctype = 'L';
        } else {
            Vec2f a = o->ctrl_pts[0], b = o->ctrl_pts[1], c = o->ctrl_pts[2];
            if ((b.x - a.x) * (c.y - a.y) - (c.x - a.x) * (b.y - a.y) == 0.0f) {
                ctype = 'L';
            } else {
                float d = 2.0f * (a.x * (b.y - c.y) + b.x * (c.y - a.y) + c.x * (a.y - b.y));
                float a_sq = a.x * a.x + a.y * a.y;
                float b_sq = b.x * b.x + b.y * b.y;
                float c_sq = c.x * c.x + c.y * c.y;
                Vec2f centre = {
                    (a_sq * (b.y - c.y) + b_sq * (c.y - a.y) + c_sq * (a.y - b.y)) / d,
                    (a_sq * (c.x - b.x) + b_sq * (a.x - c.x) + c_sq * (b.x - a.x)) / d
                };
                float r = vec_dist(centre, a);
                double t_init = atan2((double)(a.y - centre.y), (double)(a.x - centre.x));
                double t_mid = atan2((double)(b.y - centre.y), (double)(b.x - centre.x));
                double t_final = atan2((double)(c.y - centre.y), (double)(c.x - centre.x));
                const double two_pi = 6.2831854820251465;
                while (t_mid < t_init) t_mid += two_pi;
                while (t_final < t_init) t_final += two_pi;
                if (t_mid > t_final) t_final -= two_pi;
                double arc_len = fabs((t_final - t_init) * (double)r);
                int segs = (int)(arc_len * 0.125);
                if (segs > 200000) segs = 200000;
                Vec2f prev = a;
                for (int j = 1; j < segs; j++) {
                    double frac = (double)j / (double)segs;
                    double t = t_final * frac + t_init * (1.0 - frac);
                    Vec2f cur = {
                        (float)(cos(t) * (double)r) + centre.x,
                        (float)(sin(t) * (double)r) + centre.y
                    };
                    line_push(&lines, prev, cur, false);
                    prev = cur;
                }
                line_push(&lines, prev, c, false);
            }
        }
    }

    if (ctype == 'C') {
        for (size_t i = 0; i + 1 < o->ctrl_count; i++) {
            Vec2f v0 = (i > 0) ? o->ctrl_pts[i - 1] : o->ctrl_pts[i];
            Vec2f v1 = o->ctrl_pts[i];
            Vec2f v2 = o->ctrl_pts[i + 1];
            Vec2f v3 = (i + 2 < o->ctrl_count) ? o->ctrl_pts[i + 2]
                                               : (Vec2f){ v2.x + (v2.x - v1.x), v2.y + (v2.y - v1.y) };
            for (int k = 0; k < 50; k++) {
                float t0 = (float)k / 50.0f;
                float t1 = (float)(k + 1) / 50.0f;
                Vec2f p0 = { catmull_rom_f(v0.x, v1.x, v2.x, v3.x, t0), catmull_rom_f(v0.y, v1.y, v2.y, v3.y, t0) };
                Vec2f p1 = { catmull_rom_f(v0.x, v1.x, v2.x, v3.x, t1), catmull_rom_f(v0.y, v1.y, v2.y, v3.y, t1) };
                line_push(&lines, p0, p1, false);
            }
            if (lines.count > 0) lines.items[lines.count - 1].force_end = true;
        }
    } else if (ctype == 'B') {
        size_t start = 0;
        for (size_t i = 0; i < o->ctrl_count; i++) {
            if (m->version > 8) {
                bool dup = (i + 2 < o->ctrl_count) && vec_eq(o->ctrl_pts[i], o->ctrl_pts[i + 1]);
                if (!dup && i + 1 != o->ctrl_count) continue;
                append_bezier_subcurve(&o->ctrl_pts[start], i - start + 1, m->version, &lines);
                if (dup) i++;
                start = i;
            } else if (m->version > 6) {
                bool dup = (i + 2 < o->ctrl_count) && vec_eq(o->ctrl_pts[i], o->ctrl_pts[i + 1]);
                if (!dup && i + 1 != o->ctrl_count) continue;
                append_bezier_subcurve(&o->ctrl_pts[start], i - start + 1, m->version, &lines);
                if (dup) i++;
                start = i;
            } else {
                bool dup = (i > 0) && vec_eq(o->ctrl_pts[i], o->ctrl_pts[i - 1]);
                if (!dup && i + 1 != o->ctrl_count) continue;
                append_bezier_subcurve(&o->ctrl_pts[start], i - start + 1, m->version, &lines);
                start = i;
            }
        }
    } else if (ctype == 'L') {
        for (size_t i = 1; i < o->ctrl_count; i++) {
            line_push(&lines, o->ctrl_pts[i - 1], o->ctrl_pts[i], true);
            lines.items[lines.count - 1].force_end = true;
        }
    }

    double curve_len = 0.0;
    for (size_t i = 0; i < lines.count; i++) {
        curve_len += (double)lines.items[i].rho;
    }

    double tick_dist = (m->version < 8)
                           ? m->slider_scoring_dist
                           : (m->slider_scoring_dist / (double)timing_bpm_mult_at(m, (double)o->start_time));

    if (curve_len > 0.0) {
        if (tick_dist > o->spatial_length) tick_dist = o->spatial_length;
        double excess = curve_len - o->spatial_length;
        while (lines.count > 0) {
            LineSeg *last = &lines.items[lines.count - 1];
            float dist = vec_dist(last->p1, last->p2);
            if ((double)dist > excess + 0.0001) {
                if (!vec_eq(last->p1, last->p2)) {
                    float nx = (last->p2.x - last->p1.x) / dist;
                    float ny = (last->p2.y - last->p1.y) / dist;
                    float keep = last->rho - (float)excess;
                    last->p2.x = last->p1.x + nx * keep;
                    last->p2.y = last->p1.y + ny * keep;
                    last->rho = vec_dist(last->p1, last->p2);
                }
                break;
            }
            lines.count--;
            excess -= (double)dist;
        }
    }

    if (lines.count == 0) {
        free(lines.items);
        o->end_time = o->start_time;
        o->end_pos = o->base_pos;
        o->pos2 = o->base_pos;
        return true;
    }

    double *cum_len = (double *)xmalloc(lines.count * sizeof(double));
    double total_len = 0.0;
    for (size_t i = 0; i < lines.count; i++) {
        total_len += (double)lines.items[i].rho;
        cum_len[i] = total_len;
    }
    o->pos2 = lines.items[lines.count - 1].p2;

    size_t move_cap = lines.count * (size_t)o->segment_count;
    o->moves = (BallMove *)xmalloc(move_cap * sizeof(BallMove));
    o->move_count = 0;

    size_t tick_cap = 64;
    o->ticks = (int *)xmalloc(tick_cap * sizeof(int));
    o->tick_count = 0;

    double scored_dist = 0.0;
    double cur_time = (double)o->start_time;
    double dist_accum = 0.0;
    Vec2f seg_end = o->base_pos;

    for (int seg = 0; seg < o->segment_count; seg++) {
        double dist_remaining = total_len;
        bool reached_end = false;
        double min_dist_from_end = 0.01 * o->velocity;
        bool rev = (seg % 2) == 1;
        long start_idx = rev ? (long)lines.count - 1 : 0;
        long end_idx = rev ? -1 : (long)lines.count;
        long step = rev ? -1 : 1;

        for (long idx = start_idx; idx != end_idx; idx += step) {
            LineSeg *ls = &lines.items[idx];
            float seg_len = (float)(cum_len[idx] - (idx == 0 ? 0.0 : cum_len[idx - 1]));
            Vec2f v_start = rev ? ls->p2 : ls->p1;
            Vec2f v_end = rev ? ls->p1 : ls->p2;
            seg_end = v_end;

            double seg_dur = (double)(1000.0f * seg_len) / o->velocity;
            BallMove bm;
            bm.start = v_start;
            bm.end = v_end;
            bm.t1 = (int)cur_time;
            bm.t2 = (int)(cur_time + seg_dur);
            o->moves[o->move_count++] = bm;

            cur_time += seg_dur;
            dist_accum += (double)seg_len;
            while (tick_dist > 0.0 && dist_accum >= tick_dist && !reached_end) {
                scored_dist += tick_dist;
                dist_accum -= tick_dist;
                dist_remaining -= tick_dist;
                reached_end = (dist_remaining <= min_dist_from_end);
                if (reached_end) break;
                int t_tick = (int)((double)o->start_time + (double)((float)scored_dist) / o->velocity * 1000.0);
                if (o->tick_count == tick_cap) {
                    tick_cap *= 2;
                    o->ticks = (int *)xrealloc(o->ticks, tick_cap * sizeof(int));
                }
                o->ticks[o->tick_count++] = t_tick;
            }
        }

        scored_dist += dist_accum;
        int t_end_span = (int)((double)o->start_time + (double)((float)scored_dist) / o->velocity * 1000.0);
        if (o->tick_count == tick_cap) {
            tick_cap *= 2;
            o->ticks = (int *)xrealloc(o->ticks, tick_cap * sizeof(int));
        }
        o->ticks[o->tick_count++] = t_end_span;

        if (reached_end) {
            dist_accum = 0.0;
        } else {
            scored_dist -= (tick_dist - dist_accum);
            dist_accum = tick_dist - dist_accum;
        }
    }

    o->end_pos = seg_end;
    o->end_time = (int)cur_time;
    if (o->tick_count > 0) {
        int half = o->start_time + (o->end_time - o->start_time) / 2;
        int adj = o->ticks[o->tick_count - 1] - 36;
        o->ticks[o->tick_count - 1] = adj > half ? adj : half;
    }

    o->ticks_per_span = (int)o->tick_count / o->segment_count;
    o->repeat_count = 0;
    if (o->ticks_per_span > 0 && o->tick_count > 1) {
        o->repeat_points = (int *)xmalloc((o->tick_count) * sizeof(int));
        for (size_t i = 0; i + 1 < o->tick_count; i++) {
            if ((int)(i + 1) % o->ticks_per_span == 0) {
                o->repeat_points[o->repeat_count++] = o->ticks[i];
            }
        }
    }

    free(cum_len);
    free(lines.items);
    return true;
}

static void apply_object_stack_offset(HitObject *o, float stack_offset) {
    float dx = (float)o->stack_count * stack_offset;
    float dy = (float)o->stack_count * stack_offset;
    o->pos.x = o->base_pos.x - dx;
    o->pos.y = o->base_pos.y - dy;
    if (o->kind == OBJ_SLIDER) {
        o->pos2.x -= dx;
        o->pos2.y -= dy;
        o->end_pos.x -= dx;
        o->end_pos.y -= dy;
        for (size_t i = 0; i < o->move_count; i++) {
            o->moves[i].start.x -= dx;
            o->moves[i].start.y -= dy;
            o->moves[i].end.x -= dx;
            o->moves[i].end.y -= dy;
        }
    } else {
        o->pos2 = o->pos;
        o->end_pos = o->pos;
    }
}

static void apply_stacking(Beatmap *m) {
    int n = (int)m->obj_count;
    if (n <= 0) return;

    for (int i = 0; i < n; i++) {
        m->objects[i].stack_count = 0;
        if (m->objects[i].kind == OBJ_SLIDER) {
            build_slider_geometry(m, &m->objects[i]);
        } else if (m->objects[i].kind == OBJ_SPINNER) {
            int dur = m->objects[i].end_time - m->objects[i].start_time;
            m->objects[i].rotation_req = (int)((double)((float)dur / 1000.0f) * m->spinner_rot_ratio);
            m->objects[i].max_accel = 0.00008 + fmax(0.0, (5000.0 - (double)dur) / 1000.0 / 2000.0);
            m->objects[i].total_score_frame_variance = 16.666666666666668;
        }
    }

    float stack_dist = (float)m->preempt * m->stack_leniency;
    if (m->version > 5) {
        int extended_end = n - 1;
        for (int i = n - 1; i >= 0; i--) {
            int stack_base = i;
            for (int j = stack_base + 1; j < n; j++) {
                HitObject *ob = &m->objects[stack_base];
                if (ob->kind == OBJ_SPINNER) break;
                HitObject *oj = &m->objects[j];
                if (oj->kind == OBJ_SPINNER) continue;
                if ((float)(oj->start_time - ob->end_time) > stack_dist) break;
                Vec2f ob_end = ob->end_pos;
                if (vec_dist(ob->base_pos, oj->base_pos) < 3.0f ||
                    (ob->kind == OBJ_SLIDER && vec_dist(ob_end, oj->base_pos) < 3.0f)) {
                    stack_base = j;
                    oj->stack_count = 0;
                }
            }
            if (stack_base > extended_end) {
                extended_end = stack_base;
                if (extended_end == n - 1) break;
            }
        }

        int extended_start = 0;
        for (int i = extended_end; i > 0; i--) {
            int k = i;
            HitObject *oi = &m->objects[i];
            if (oi->stack_count != 0 || oi->kind == OBJ_SPINNER) continue;

            if (oi->kind == OBJ_CIRCLE) {
                while (--k >= 0) {
                    HitObject *ok = &m->objects[k];
                    if (ok->kind == OBJ_SPINNER) continue;
                    if ((float)(oi->start_time - ok->end_time) > stack_dist) break;
                    if (k < extended_start) {
                        ok->stack_count = 0;
                        extended_start = k;
                    }
                    if (ok->kind == OBJ_SLIDER && vec_dist(ok->end_pos, oi->base_pos) < 3.0f) {
                        int offset = oi->stack_count - ok->stack_count + 1;
                        for (int j = k + 1; j <= i; j++) {
                            if (vec_dist(ok->end_pos, m->objects[j].base_pos) < 3.0f) {
                                m->objects[j].stack_count -= offset;
                            }
                        }
                        break;
                    }
                    if (vec_dist(ok->base_pos, oi->base_pos) < 3.0f) {
                        ok->stack_count = oi->stack_count + 1;
                        oi = ok;
                    }
                }
            } else if (oi->kind == OBJ_SLIDER) {
                while (--k >= 0) {
                    HitObject *ok = &m->objects[k];
                    if (ok->kind == OBJ_SPINNER) continue;
                    if ((float)(oi->start_time - ok->start_time) > stack_dist) break;
                    if (vec_dist(ok->end_pos, oi->base_pos) < 3.0f) {
                        ok->stack_count = oi->stack_count + 1;
                        oi = ok;
                    }
                }
            }
        }
        for (int i = 0; i < n; i++) {
            apply_object_stack_offset(&m->objects[i], m->stack_offset);
        }
    } else {
        /* Legacy stacking for beatmap format <= v5 */
        for (int i = 0; i < n; i++) {
            HitObject *oi = &m->objects[i];
            int end_t = oi->end_time;
            if (oi->stack_count == 0 || oi->kind == OBJ_SLIDER) {
                int slider_stack = 0;
                for (int j = i + 1; j < n && (float)m->objects[j].start_time - stack_dist <= (float)end_t; j++) {
                    HitObject *oj = &m->objects[j];
                    if (vec_dist(oj->pos, oi->pos) < 3.0f) {
                        oi->stack_count++;
                        end_t = oj->end_time;
                    } else if (vec_dist(oj->pos, oi->pos2) < 3.0f) {
                        slider_stack++;
                        oj->stack_count -= slider_stack;
                        end_t = oj->end_time;
                    }
                }
            }
            if (oi->stack_count != 0) {
                apply_object_stack_offset(oi, m->stack_offset);
            }
        }
    }
}

/* =========================================================================
 * Replay Frame Parsing
 * ========================================================================= */

typedef struct {
    int time;
    float x;
    float y;
    uint32_t buttons;
    bool left;
    bool right;
} ReplayFrame;

typedef struct {
    ReplayFrame *items;
    size_t count;
    size_t cap;
} FrameList;

static void frame_push(FrameList *list, ReplayFrame f) {
    if (list->count == list->cap) {
        list->cap = list->cap ? list->cap * 2 : 1024;
        list->items = (ReplayFrame *)xrealloc(list->items, list->cap * sizeof(ReplayFrame));
    }
    list->items[list->count++] = f;
}

static bool parse_frames(char *buf, FrameList *out, char *err, size_t err_sz) {
    memset(out, 0, sizeof(*out));
    int64_t abs_time = 0;
    char *p = buf;
    while (*p) {
        char *tok = p;
        char *comma = strchr(p, ',');
        if (comma) {
            *comma = '\0';
            p = comma + 1;
        } else {
            p += strlen(p);
        }
        tok = trim_ws(tok);
        if (*tok == '\0') continue;

        char *cols[5];
        int nc = split_char(tok, '|', cols, 5);
        if (nc < 4) continue;
        if (strcmp(cols[0], "-12345") == 0) continue;

        double dt = 0.0, fx = 0.0, fy = 0.0;
        if (!parse_double_strict(cols[0], &dt) ||
            !parse_double_strict(cols[1], &fx) ||
            !parse_double_strict(cols[2], &fy)) {
            free(out->items);
            snprintf(err, err_sz, "invalid or non-finite replay frame");
            return false;
        }
        int64_t dt_i = (int64_t)llround(dt);
        if (dt_i < -100000000 || dt_i > 100000000) {
            free(out->items);
            snprintf(err, err_sz, "replay frame delta out of range");
            return false;
        }
        abs_time += dt_i;
        int btn_i = parse_int_or(cols[3], 0);
        uint32_t btn = (uint32_t)(btn_i & 0x1f);

        ReplayFrame f;
        f.time = (int)abs_time;
        f.x = (float)fx;
        f.y = (float)fy;
        f.buttons = btn;
        f.left = (btn & (BTN_M1 | BTN_K1)) != 0;
        f.right = (btn & (BTN_M2 | BTN_K2)) != 0;
        frame_push(out, f);
    }

    if (out->count < 2) {
        free(out->items);
        snprintf(err, err_sz, "replay has insufficient input frames");
        return false;
    }

    /* Lazer-exported .osr files omit Stable's initial dummy frame (0|256|-500|0).
       Prepend a sentinel so the first real frame is processed as a scorable frame. */
    if (out->items[0].y != -500.0f || out->items[0].buttons != 0) {
        int t0 = out->items[0].time < 1 ? out->items[0].time - 1 : 0;
        ReplayFrame sentinel = { t0, 256.0f, -500.0f, 0, false, false };
        frame_push(out, sentinel);
        memmove(&out->items[1], &out->items[0], (out->count - 1) * sizeof(ReplayFrame));
        out->items[0] = sentinel;
    }
    return true;
}

/* =========================================================================
 * Scoring & Simulation State
 * ========================================================================= */

typedef struct {
    const Beatmap *map;
    uint32_t mods;
    int version;
    bool use_v2;
    bool use_old_spinner;

    double hp_drop_rate;
    double hp_mult_normal;
    double hp_mult_combo_end;
    double hp;
    double hp_uncapped;
    int recoveries;

    double mod_mult_v1;
    double mod_mult_v2;
    double score_mult_v1;

    /* ScoreV2 accumulator */
    double sv2_combo_max;
    int sv2_max_accurate;
    double sv2_combo_portion;
    double sv2_bonus_portion;
    int sv2_combo_at_hit;
    bool sv2_has_changes;

    /* Live score counters */
    int count300;
    int count100;
    int count50;
    int count_geki;
    int count_katu;
    int count_miss;
    int combo;
    int max_combo;
    int total_hits_possible;
    int64_t score_v1;
    bool v1_overflow;
    bool failed;

    int combo_katu;
    int combo_bad;
} SimScore;

static double calc_mod_multiplier_v1(uint32_t mods) {
    double mult = 1.0;
    if (mods & MOD_NF) mult *= 0.5;
    if (mods & MOD_EZ) mult *= 0.5;
    if (mods & MOD_HT) mult *= 0.3;
    if (mods & MOD_HD) mult *= 1.06;
    if (mods & MOD_HR) mult *= 1.06;
    if (mods & MOD_DT) mult *= 1.12;
    if (mods & MOD_FL) mult *= 1.12;
    if (mods & MOD_SO) mult *= 0.9;
    return mult;
}

static double calc_mod_multiplier_v2(uint32_t mods) {
    double mult = 1.0;
    if (mods & MOD_HR) {
        mods &= ~MOD_HR;
        mult *= 1.1;
    }
    if (mods & MOD_DT) {
        mods &= ~MOD_DT;
        mult *= 1.2;
    }
    /* In osu!stable ScoreV2, NoFail has multiplier 1.0 */
    mods &= ~MOD_NF;
    return mult * calc_mod_multiplier_v1(mods);
}

static int calc_peppy_stars(const Beatmap *m) {
    float density = ((float)m->obj_count / (float)m->drain_length_sec) * 8.0f;
    if (m->drain_length_sec <= 0 || isnan(density) || density > 16.0f) {
        density = 16.0f;
    } else if (density < 0.0f) {
        density = 0.0f;
    }
    double val = (double)((m->hp + m->od + m->cs + density) / 38.0f * 5.0f);
    return (int)rint(val);
}

static void sim_hp_inc(SimScore *s, double amount) {
    s->hp_uncapped += amount;
    s->hp = clampd(s->hp + amount, 0.0, 200.0);
}

static void sim_hp_dec(SimScore *s, double amount) {
    s->hp_uncapped = fmax(0.0, s->hp_uncapped - amount);
    s->hp = fmax(0.0, s->hp - amount);
}

static int sv2_base_value(int hit_value) {
    switch (hit_value & ~7) {
        case HIT_SLIDER_TICK: return 10;
        case HIT_SLIDER_REPEAT:
        case HIT_SLIDER_END: return 30;
        case HIT_50: return 50;
        case HIT_100:
        case HIT_SPINNER_POINTS: return 100;
        case HIT_300: return 300;
        case HIT_SPINNER_BONUS: return 500;
        default: return 0;
    }
}

static void sv2_add_change(SimScore *s, int hit_value, bool combo_inc) {
    int c = s->sv2_has_changes ? s->sv2_combo_at_hit : 0;
    if (combo_inc) {
        c = (hit_value > 0) ? (c + 1) : 0;
    }
    s->sv2_combo_at_hit = c;
    s->sv2_has_changes = true;
    int base = sv2_base_value(hit_value);
    if (hit_value & (HIT_SPINNER_POINTS | HIT_SPINNER_BONUS)) {
        s->sv2_bonus_portion += (double)base;
    } else {
        s->sv2_combo_portion += (double)base * (1.0 + (double)c / 10.0);
    }
}

static int64_t sim_total_score_v2(const SimScore *s) {
    if (s->sv2_max_accurate == 0 || s->sv2_combo_max <= 0.0) return 0;
    int total_hits = s->count50 + s->count100 + s->count300 + s->count_miss;
    float acc = (total_hits > 0)
                    ? (float)(s->count50 * 50 + s->count100 * 100 + s->count300 * 300) / (float)(total_hits * 300)
                    : 1.0f;
    double raw = (700000.0 * s->sv2_combo_portion / s->sv2_combo_max +
                  300000.0 * pow((double)acc, 10.0) * ((double)total_hits / (double)s->sv2_max_accurate) +
                  s->sv2_bonus_portion) *
                 s->mod_mult_v2;
    return (int64_t)llrint(raw);
}

static void sim_add_v1_points(SimScore *s, int pts) {
    if (s->v1_overflow) return;
    if (pts < 0 || s->score_v1 > (int64_t)INT_MAX - (int64_t)pts) {
        s->v1_overflow = true;
        s->score_v1 = (int64_t)INT_MAX + 1;
        return;
    }
    s->score_v1 += pts;
}

static void sim_check_failed(SimScore *s) {
    if (s->hp <= 0.0 && !(s->mods & MOD_NF)) {
        if (s->recoveries > 0) {
            if (s->hp < 160.0) {
                sim_hp_inc(s, 160.0);
            }
            s->recoveries--;
        } else {
            s->failed = true;
        }
    }
}

static void sim_increase_score_hit(SimScore *s, int value, bool is_slider, bool live) {
    if (value == HIT_IGNORE) return;

    bool combo_inc = true;
    int pts = 0;
    bool combo_mult = false;
    double hp_delta = 0.0;
    int masked = value;
    if (masked > 0) masked &= ~0x00c10000;

    switch (masked) {
        case HIT_MISS_HP_NO_COMBO:
            hp_delta = map_diff_range((double)s->map->hp, -4.0, -15.0, -28.0, s->mods);
            combo_inc = false;
            break;
        case HIT_MISS_HP_ONLY:
            hp_delta = map_diff_range((double)s->map->hp, -4.0, -15.0, -28.0, s->mods);
            break;
        case HIT_MISS:
            hp_delta = map_diff_range((double)s->map->hp, -6.0, -25.0, -40.0, s->mods);
            if (live) s->count_miss++;
            break;
        case HIT_SLIDER_TICK:
            pts = 10;
            hp_delta = s->hp_mult_normal * 3.0;
            break;
        case HIT_SLIDER_REPEAT:
        case HIT_SLIDER_END:
            pts = 30;
            hp_delta = s->hp_mult_normal * 4.0;
            break;
        case HIT_50:
            pts = 50;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_normal * map_diff_range((double)s->map->hp, 3.2, 0.4, 0.4, s->mods);
            if (live) s->count50++;
            break;
        case HIT_100:
            pts = 100;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_normal * map_diff_range((double)s->map->hp, 17.6, 2.2, 2.2, s->mods);
            if (live) s->count100++;
            break;
        case HIT_300:
            pts = 300;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_normal * 6.0;
            if (live) s->count300++;
            break;
        case (HIT_50 | HIT_ADD_MU):
            pts = 50;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_combo_end * 6.0 + s->hp_mult_normal * map_diff_range((double)s->map->hp, 3.2, 0.4, 0.4, s->mods);
            if (live) s->count50++;
            break;
        case (HIT_100 | HIT_ADD_MU):
            pts = 100;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_combo_end * 6.0 + s->hp_mult_normal * map_diff_range((double)s->map->hp, 17.6, 2.2, 2.2, s->mods);
            if (live) s->count100++;
            break;
        case (HIT_300 | HIT_ADD_MU):
            pts = 300;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_combo_end * 6.0 + s->hp_mult_normal * 6.0;
            if (live) s->count300++;
            break;
        case (HIT_100 | HIT_ADD_KATU):
            pts = 100;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_combo_end * 10.0 + s->hp_mult_normal * map_diff_range((double)s->map->hp, 17.6, 2.2, 2.2, s->mods);
            if (live) {
                s->count100++;
                s->count_katu++;
            }
            break;
        case (HIT_300 | HIT_ADD_KATU):
            pts = 300;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_combo_end * 10.0 + s->hp_mult_normal * 6.0;
            if (live) {
                s->count300++;
                s->count_katu++;
            }
            break;
        case (HIT_300 | HIT_ADD_GEKI):
            pts = 300;
            combo_inc = !is_slider;
            combo_mult = true;
            hp_delta = s->hp_mult_combo_end * 14.0 + s->hp_mult_normal * 6.0;
            if (live) {
                s->count300++;
                s->count_geki++;
            }
            break;
        case HIT_SPINNER_SPIN:
            pts = 0;
            hp_delta = s->hp_mult_normal * 1.7;
            combo_inc = false;
            break;
        case HIT_SPINNER_POINTS:
            pts = 100;
            hp_delta = s->hp_mult_normal * 1.7;
            combo_inc = false;
            break;
        case HIT_SPINNER_BONUS:
            pts = 1100;
            hp_delta = s->hp_mult_normal * 2.0;
            combo_inc = false;
            break;
        default:
            combo_inc = false;
            break;
    }

    if (combo_mult && !s->use_v2) {
        int c_prev = s->combo > 1 ? s->combo - 1 : 0;
        double bonus = (double)c_prev * ((double)(pts / 25) * s->score_mult_v1);
        if (live) {
            if (bonus < 0.0 || bonus >= (double)((int64_t)INT_MAX - pts + 1)) {
                s->v1_overflow = true;
                s->score_v1 = (int64_t)INT_MAX + 1;
            } else {
                pts += (int)bonus;
            }
        }
    }

    if (combo_inc) {
        if (value > 0) {
            s->combo++;
            if (s->combo > s->max_combo) s->max_combo = s->combo;
        } else {
            s->combo = 0;
            if (live && (s->mods & MOD_SD)) {
                s->hp = 0.0;
                s->hp_uncapped = 0.0;
            }
        }
    }

    if (hp_delta > 0.0) sim_hp_inc(s, hp_delta);
    else if (hp_delta < 0.0) sim_hp_dec(s, -hp_delta);

    if (s->use_v2) {
        sv2_add_change(s, value, combo_inc);
    } else if (live) {
        sim_add_v1_points(s, pts);
    }

    if (live) {
        sim_check_failed(s);
    }
}

static void sim_init(SimScore *s, const Beatmap *m, uint32_t mods, int version) {
    memset(s, 0, sizeof(*s));
    s->map = m;
    s->mods = mods;
    s->version = version;
    s->use_v2 = (mods & MOD_V2) != 0;
    s->use_old_spinner = (version < 20190510);
    s->mod_mult_v1 = calc_mod_multiplier_v1(mods);
    s->mod_mult_v2 = calc_mod_multiplier_v2(mods);
    s->score_mult_v1 = (double)calc_peppy_stars(m) * s->mod_mult_v1;

    /* RulesetOsu.CalculateHpDropRate() — also precomputes ScoreV2 maximums */
    double drop = 0.05;
    double hp_diff = (double)m->hp;
    double lowest_ever = map_diff_range(hp_diff, 195.0, 160.0, 60.0, mods);
    double lowest_combo_end = map_diff_range(hp_diff, 198.0, 170.0, 80.0, mods);
    double lowest_end = map_diff_range(hp_diff, 198.0, 180.0, 80.0, mods);
    double recovery_avail = map_diff_range(hp_diff, 8.0, 4.0, 0.0, mods);

    s->hp_mult_normal = 1.0;
    s->hp_mult_combo_end = 1.0;

    int iter_guard = 0;
    bool retry;
    do {
        iter_guard++;
        s->total_hits_possible = 0;
        s->hp = 200.0;
        s->hp_uncapped = 200.0;
        s->combo = 0;
        s->max_combo = 0;
        s->count300 = s->count100 = s->count50 = s->count_geki = s->count_katu = s->count_miss = 0;
        s->sv2_combo_portion = 0.0;
        s->sv2_bonus_portion = 0.0;
        s->sv2_combo_at_hit = 0;
        s->sv2_has_changes = false;

        int last_time = m->objects[0].start_time - m->preempt;
        retry = false;
        size_t br_idx = 0;
        int combo_too_low = 0;

        for (size_t i = 0; i < m->obj_count; i++) {
            const HitObject *o = &m->objects[i];
            int local_last = last_time;
            int break_time = 0;
            if (br_idx < m->break_count) {
                const BreakPeriod *br = &m->breaks[br_idx];
                if (br->start_time >= local_last && br->end_time <= o->start_time) {
                    break_time = (m->version < 8) ? (br->end_time - br->start_time) : (br->end_time - local_last);
                    br_idx++;
                }
            }
            sim_hp_dec(s, drop * (double)(o->start_time - (last_time + break_time)));
            last_time = o->end_time;
            if (s->hp <= lowest_ever) {
                retry = true;
                drop *= 0.96;
                break;
            }
            double decr = drop * (double)(o->end_time - o->start_time);
            double under = fmin(0.0, s->hp - decr);
            sim_hp_dec(s, decr);

            if (o->kind == OBJ_SLIDER) {
                int repeats = (int)o->repeat_count + 2;
                int ticks = (int)o->tick_count - (int)o->repeat_count - 1;
                if (ticks < 0) ticks = 0;
                s->total_hits_possible += repeats + ticks - 1;
                for (int j = 0; j < repeats; j++) sim_increase_score_hit(s, HIT_SLIDER_REPEAT, true, false);
                for (int j = 0; j < ticks; j++) sim_increase_score_hit(s, HIT_SLIDER_TICK, true, false);
            } else if (o->kind == OBJ_SPINNER) {
                for (int j = 0; j < o->rotation_req; j++) sim_increase_score_hit(s, HIT_SPINNER_POINTS, false, false);
            }

            if (under < 0.0 && s->hp + under <= lowest_ever) {
                retry = true;
                drop *= 0.96;
                break;
            }

            bool is_slider = (o->kind == OBJ_SLIDER);
            if (i == m->obj_count - 1 || m->objects[i + 1].new_combo) {
                sim_increase_score_hit(s, HIT_300 | HIT_ADD_GEKI, is_slider, false);
                if (s->hp < lowest_combo_end && ++combo_too_low > 2) {
                    s->hp_mult_combo_end *= 1.07;
                    s->hp_mult_normal *= 1.03;
                    retry = true;
                    break;
                }
            } else {
                sim_increase_score_hit(s, HIT_300, is_slider, false);
            }
            s->total_hits_possible++;
        }

        if (!retry && s->hp < lowest_end) {
            retry = true;
            drop *= 0.94;
            s->hp_mult_combo_end *= 1.01;
            s->hp_mult_normal *= 1.01;
        }
        double recovery = (s->hp_uncapped - 200.0) / (double)m->obj_count;
        if (!retry && recovery < recovery_avail) {
            retry = true;
            drop *= 0.96;
            s->hp_mult_combo_end *= 1.02;
            s->hp_mult_normal *= 1.01;
        }
    } while (retry && iter_guard < 10000);

    /* Store ScoreV2 maximums from the final passing pass */
    s->sv2_combo_max = s->sv2_combo_portion;
    s->sv2_max_accurate = (int)m->obj_count;

    if (mods & MOD_HT) drop *= 0.75;
    s->hp_drop_rate = drop;

    /* Reset live gameplay counters */
    s->hp = 200.0;
    s->hp_uncapped = 200.0;
    s->recoveries = (!(mods & MOD_SD) && (mods & MOD_EZ)) ? 2 : 0;
    s->combo = 0;
    s->max_combo = 0;
    s->count300 = s->count100 = s->count50 = s->count_geki = s->count_katu = s->count_miss = 0;
    s->score_v1 = 0;
    s->v1_overflow = false;
    s->failed = false;
    s->combo_katu = 0;
    s->combo_bad = 0;
    s->sv2_combo_portion = 0.0;
    s->sv2_bonus_portion = 0.0;
    s->sv2_combo_at_hit = 0;
    s->sv2_has_changes = false;
}

static bool obj_is_visible(const Beatmap *m, const HitObject *o, int audio_time) {
    if (o->kind == OBJ_SPINNER) {
        return audio_time >= o->start_time - 400 && audio_time <= o->end_time;
    }
    int approach = m->preempt;
    return audio_time >= o->start_time - approach && audio_time <= o->end_time + 240;
}

static int hit_object_dispatch(SimScore *s, Beatmap *m, size_t idx, int val) {
    HitObject *o = &m->objects[idx];
    if (val == HIT_IGNORE) return HIT_IGNORE;

    if (s->mods & MOD_PF) {
        switch (val & 0x1f000706) {
            case HIT_50:
            case HIT_50 | HIT_ADD_MU:
            case HIT_100:
            case HIT_100 | HIT_ADD_MU:
            case HIT_100 | HIT_ADD_KATU:
                val = HIT_MISS;
                break;
            default:
                break;
        }
    }

    switch (val) {
        case HIT_100:
            s->combo_katu++;
            break;
        case HIT_MISS:
        case HIT_50:
            s->combo_bad++;
            break;
        default:
            break;
    }

    if (idx == m->obj_count - 1 || m->objects[idx + 1].new_combo) {
        bool any_unhit = false;
        if (o->kind != OBJ_SPINNER) {
            for (long k = (long)idx; k >= 0; k--) {
                if (!m->objects[k].is_hit) {
                    any_unhit = true;
                    break;
                }
                if (m->objects[k].new_combo) break;
            }
        }
        if (val > 0) {
            if (s->combo_katu == 0 && s->combo_bad == 0 && !any_unhit) {
                val |= HIT_ADD_GEKI;
            } else if (s->combo_bad == 0 && !any_unhit) {
                val |= HIT_ADD_KATU;
            } else {
                val |= HIT_ADD_MU;
            }
        }
        s->combo_katu = 0;
        s->combo_bad = 0;
    }

    sim_increase_score_hit(s, val, o->kind == OBJ_SLIDER, true);
    return val;
}

static int score_circle(const Beatmap *m, HitObject *o, int audio_time) {
    o->is_hit = true;
    int delta = abs(audio_time - o->start_time);
    int hv;
    if (delta < m->hw300) hv = HIT_300;
    else if (delta < m->hw100) hv = HIT_100;
    else if (delta < m->hw50) hv = HIT_50;
    else hv = HIT_MISS;
    o->hit_value = hv;
    return hv;
}

static int score_slider_head(const Beatmap *m, HitObject *o, int audio_time) {
    o->head_is_hit = true;
    int delta = abs(audio_time - o->start_time);
    int hv;
    if (delta < m->hw300) hv = HIT_300;
    else if (delta < m->hw100) hv = HIT_100;
    else if (delta < m->hw50) hv = HIT_50;
    else hv = HIT_MISS;
    o->head_hit_value = hv;
    return hv > 0 ? hv : HIT_MISS_HP_ONLY;
}

static int score_slider_end(const SimScore *s, HitObject *o) {
    o->is_hit = true;
    if (o->head_hit_value > 0) o->ticks_hit++;
    double frac = (double)o->ticks_hit / (double)(o->tick_count + 1);
    if (s->use_v2) {
        if (frac == 1.0 && o->head_hit_value == HIT_300) return HIT_300;
        if (frac >= 0.5 && o->head_hit_value >= HIT_100) return HIT_100;
        if (frac > 0.0) return HIT_50;
    } else {
        if (frac == 1.0) return HIT_300;
        if (frac >= 0.5) return HIT_100;
        if (frac > 0.0) return HIT_50;
    }
    return HIT_MISS;
}

static int score_spinner_end(const SimScore *s, HitObject *o) {
    o->is_hit = true;
    if (s->use_old_spinner) {
        int min_req = o->rotation_req;
        int full_req = o->rotation_req + 1;
        if (o->scoring_rotation_count < min_req) return HIT_MISS;
        if (o->scoring_rotation_count > full_req) return HIT_300;
        if (o->scoring_rotation_count > full_req - 1) return HIT_100;
        return HIT_50;
    } else {
        int min_req = o->rotation_req / 4;
        if (min_req < 0) min_req = 0;
        int full_req = o->rotation_req;
        if (o->rotation_req == 0) return HIT_300;
        if (o->scoring_rotation_count < min_req) return HIT_MISS;
        if (o->scoring_rotation_count > full_req) return HIT_300;
        if (o->scoring_rotation_count > full_req - 2) return HIT_100;
        return HIT_50;
    }
}

static int slider_get_score_points(
    const Beatmap *m,
    HitObject *o,
    int audio_time,
    Vec2f cursor,
    bool game_down,
    bool left_cond,
    bool right_cond,
    uint32_t mouse_down_btn,
    uint32_t last_btn,
    uint32_t last_btn2
) {
    if (o->is_hit || audio_time < o->start_time) return HIT_IGNORE;

    bool flag = false;
    bool flag2 = false;
    bool flag3 = game_down && (last_btn != 3u || last_btn2 != mouse_down_btn);
    if (game_down) {
        if (o->down_button == 0 || (mouse_down_btn != 3u && flag3)) {
            if (left_cond) o->down_button = 1u;
            else if (right_cond) o->down_button = 2u;
            else o->down_button = mouse_down_btn;
            flag2 = true;
        } else if ((mouse_down_btn & o->down_button) > 0) {
            flag2 = true;
        }
    } else {
        o->down_button = 0;
    }

    if (flag2 || flag3) {
        float follow_r = o->is_sliding ? (m->radius * 2.4f) : m->radius;
        const BallMove *bm = NULL;
        for (size_t i = 0; i < o->move_count; i++) {
            if (o->moves[i].t1 <= audio_time && o->moves[i].t2 >= audio_time) {
                bm = &o->moves[i];
                break;
            }
        }
        if (!bm && o->move_count > 0 && audio_time > o->moves[o->move_count - 1].t2) {
            bm = &o->moves[o->move_count - 1];
        }
        if (bm) {
            Vec2f ball;
            if (bm->t2 != bm->t1) {
                float p = 1.0f - (float)(bm->t2 - audio_time) / (float)(bm->t2 - bm->t1);
                ball.x = bm->start.x + (bm->end.x - bm->start.x) * p;
                ball.y = bm->start.y + (bm->end.y - bm->start.y) * p;
            } else {
                ball = bm->end;
            }
            flag = vec_dist_sq(cursor, ball) < follow_r * follow_r;
        }
    }

    if (flag && !o->is_sliding) {
        o->init_time = audio_time;
        o->is_sliding = true;
    }

    int result = HIT_IGNORE;
    size_t due = 0;
    while (due < o->tick_count && o->ticks[due] <= audio_time) {
        due++;
    }
    size_t processed = (size_t)(o->ticks_hit + o->ticks_missed);
    if (processed < due) {
        if (flag && o->init_time <= o->ticks[processed]) {
            o->ticks_hit++;
            if (due == o->tick_count) {
                result = HIT_SLIDER_END;
            } else if (o->ticks_per_span > 0 && ((int)due % o->ticks_per_span) != 0) {
                result = HIT_SLIDER_TICK;
            } else {
                result = HIT_SLIDER_REPEAT;
            }
        } else {
            o->ticks_missed++;
            if ((size_t)(o->ticks_hit + o->ticks_missed) != o->tick_count) {
                result = HIT_MISS_HP_ONLY;
            } else {
                result = HIT_MISS_HP_NO_COMBO;
            }
        }
    }

    if (!flag && o->is_sliding && (size_t)(o->ticks_hit + o->ticks_missed) < o->tick_count) {
        o->is_sliding = false;
    }
    return result;
}

static void spinner_update(HitObject *o, int audio_time, int elapsed_audio, uint32_t mods) {
    if (o->is_hit || audio_time < o->start_time) return;
    if (audio_time < o->end_time && audio_time > o->start_time && elapsed_audio > 0) {
        double max_delta = apply_mods_to_time(o->max_accel * (double)elapsed_audio, mods);
        if (mods & MOD_SO) {
            o->velocity_current = 0.03;
        } else if (o->velocity_theoretical > o->velocity_current) {
            o->velocity_current += fmin(o->velocity_theoretical - o->velocity_current, max_delta);
        } else {
            o->velocity_current += fmax(o->velocity_theoretical - o->velocity_current, -max_delta);
        }
        o->velocity_current = clampd(o->velocity_current, -0.05, 0.05);
        float rot = (float)(o->velocity_current * (double)elapsed_audio);
        o->float_rotation_count += fminf(1.0f, fabsf((float)((double)rot / M_PI)));
    }
}

static int spinner_get_score_points(
    HitObject *o,
    int audio_time,
    int last_scorable_time,
    bool scorable_frame,
    Vec2f cursor,
    bool left_down,
    bool right_down,
    uint32_t mods,
    bool use_old_spinner
) {
    if (!scorable_frame) return HIT_IGNORE;
    double dt = (last_scorable_time > 0) ? (double)(audio_time - last_scorable_time) : 16.666666666666668;
    if (dt < 0.0) return HIT_IGNORE;

    double angle = atan2((double)(cursor.y - 192.0f), (double)(cursor.x - 256.0f));
    if (!o->has_last_angle) {
        o->last_angle = use_old_spinner ? 0.0 : angle;
        o->has_last_angle = true;
    }
    double d_angle = angle - o->last_angle;
    if (angle - o->last_angle < -M_PI) {
        d_angle = M_PI * 2.0 + angle - o->last_angle;
    } else if (o->last_angle - angle < -M_PI) {
        d_angle = -M_PI * 2.0 - o->last_angle + angle;
    }

    double decay = pow(0.999, dt);
    o->total_score_frame_variance = decay * o->total_score_frame_variance + (1.0 - decay) * dt;

    if (d_angle == 0.0) {
        o->velocity_theoretical = (o->zero_count++ < 1) ? (o->velocity_theoretical / 3.0) : 0.0;
    } else {
        o->zero_count = 0;
        if ((!left_down && !right_down) || audio_time < o->start_time || audio_time > o->end_time) {
            d_angle = 0.0;
        }
        if (fabs(d_angle) < M_PI) {
            if (apply_mods_to_time(o->total_score_frame_variance, mods) > 17.333332697550457) {
                double t_mod = apply_mods_to_time(dt, mods);
                o->velocity_theoretical = (t_mod > 0.0) ? (d_angle / t_mod) : 0.0;
            } else {
                o->velocity_theoretical = d_angle / 16.666666666666668;
            }
        } else {
            o->velocity_theoretical = 0.0;
        }
    }
    o->last_angle = angle;

    int rc = (int)o->float_rotation_count;
    if (rc == o->last_rotation_count) return HIT_IGNORE;
    o->scoring_rotation_count++;
    o->last_rotation_count = rc;

    if (o->scoring_rotation_count > o->rotation_req + 3 &&
        (o->scoring_rotation_count - (o->rotation_req + 3)) % 2 == 0) {
        return HIT_SPINNER_BONUS;
    }
    if (o->scoring_rotation_count > 1 && o->scoring_rotation_count % 2 == 0) {
        return HIT_SPINNER_POINTS;
    }
    if (o->scoring_rotation_count > 1) {
        return HIT_SPINNER_SPIN;
    }
    return HIT_IGNORE;
}

static void find_minimal_window(const Beatmap *m, int audio_time, size_t *out_lo, size_t *out_hi) {
    int win_lo = audio_time - m->preempt;
    int win_hi = audio_time + m->preempt;
    size_t n = m->obj_count;
    /* Match HitObjectManager.UpdateBasic binary search on EndTime >= win_lo */
    size_t lo = 0, hi = n;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (m->objects[mid].end_time < win_lo) lo = mid + 1;
        else hi = mid;
    }
    if (lo >= n) {
        *out_lo = n;
        *out_hi = n;
        return;
    }
    size_t end = lo;
    while (end + 1 < n && m->objects[end].start_time <= win_hi) {
        end++;
    }
    *out_lo = lo;
    *out_hi = end + 1;
}

static bool simulate_replay(Beatmap *m, const FrameList *frames, uint32_t mods, int version, SimScore *out, char *err, size_t err_sz) {
    sim_init(out, m, mods, version);

    int last_obj_end = 0;
    for (size_t i = 0; i < m->obj_count; i++) {
        if (m->objects[i].end_time > last_obj_end) last_obj_end = m->objects[i].end_time;
    }
    if (last_obj_end > MAX_END_TIME) {
        snprintf(err, err_sz, "beatmap exceeds supported duration limit");
        return false;
    }

    int last_input_time = frames->items[frames->count - 1].time;
    if (last_input_time < m->objects[m->obj_count - 1].start_time - m->hw50) {
        snprintf(err, err_sz, "replay ended before the final object could be judged");
        return false;
    }

    size_t replay_idx = 0;
    int start_time = m->objects[0].start_time - m->preempt - 20;
    if (frames->count > 1 && frames->items[1].time < start_time) start_time = frames->items[1].time;
    if (-200 < start_time) start_time = -200;

    int host_time = start_time;
    int end_host = last_obj_end + m->hw50 + 50;
    if (last_input_time + 16 > end_host) end_host = last_input_time + 16;

    int last_audio_time = start_time;
    int time_last_frame = start_time;
    int last_scorable_time = 0;
    bool has_last_scoring_time = false;
    int last_scoring_time = 0;

    bool left_btn = false, right_btn = false;
    bool left_last = false, right_last = false;
    uint32_t last_btn_state = 0;
    uint32_t mouse_down_btn = 0, last_mouse_btn = 0, last_mouse_btn2 = 0;
    bool game_down = false;
    Vec2f cursor = { 256.0f, -500.0f };
    bool is_spin = false;
    int active_idx = -1;

    size_t br_idx = 0;
    int resume_after_break = -1;

    while (host_time <= end_host) {
        int sub_iter = 0;
        bool need_more = false;
        do {
            need_more = false;
            int audio_time = host_time;
            bool new_frame = false;
            bool scorable = false;
            bool replay_to_end = (replay_idx >= frames->count - 1);

            if (!replay_to_end) {
                if (frames->items[replay_idx + 1].time <= audio_time) {
                    replay_idx++;
                    new_frame = true;
                }
                need_more = (audio_time - frames->items[replay_idx].time > 16) && new_frame;
                if (need_more) {
                    while (replay_idx < frames->count - 1 &&
                           !frames->items[replay_idx].left &&
                           !frames->items[replay_idx].right &&
                           frames->items[replay_idx + 1].time <= audio_time &&
                           frames->items[replay_idx].left == left_last &&
                           frames->items[replay_idx].right == right_last &&
                           frames->items[replay_idx].buttons == last_btn_state &&
                           !is_spin) {
                        replay_idx++;
                    }
                }
                const ReplayFrame *cur = &frames->items[replay_idx];
                if (new_frame) {
                    audio_time = cur->time;
                    scorable = true;
                    left_btn = cur->left;
                    right_btn = cur->right;
                    cursor.x = clampf(cur->x, -500.0f, 1000.0f);
                    cursor.y = clampf(cur->y, -500.0f, 1000.0f);
                    last_btn_state = cur->buttons;
                } else {
                    size_t i1, i2;
                    if (cur->time == frames->items[replay_idx + 1].time) {
                        cursor.x = clampf(cur->x, -500.0f, 1000.0f);
                        cursor.y = clampf(cur->y, -500.0f, 1000.0f);
                    } else if (cur->time >= audio_time) {
                        i1 = replay_idx > 0 ? replay_idx - 1 : 0;
                        i2 = replay_idx;
                        const ReplayFrame *f1 = &frames->items[i1];
                        const ReplayFrame *f2 = &frames->items[i2];
                        float amt = (f2->time == f1->time) ? 0.0f : fmaxf(0.0f, 1.0f - (float)(f2->time - audio_time) / (float)(f2->time - f1->time));
                        cursor.x = clampf(f1->x + (f2->x - f1->x) * amt, -500.0f, 1000.0f);
                        cursor.y = clampf(f1->y + (f2->y - f1->y) * amt, -500.0f, 1000.0f);
                    } else {
                        i1 = replay_idx;
                        i2 = (replay_idx + 1 < frames->count) ? replay_idx + 1 : frames->count - 1;
                        const ReplayFrame *f1 = &frames->items[i1];
                        const ReplayFrame *f2 = &frames->items[i2];
                        float amt = (f2->time == f1->time) ? 0.0f : fmaxf(0.0f, 1.0f - (float)(f2->time - audio_time) / (float)(f2->time - f1->time));
                        cursor.x = clampf(f1->x + (f2->x - f1->x) * amt, -500.0f, 1000.0f);
                        cursor.y = clampf(f1->y + (f2->y - f1->y) * amt, -500.0f, 1000.0f);
                    }
                }
            } else {
                scorable = true;
            }

            int elapsed_audio = audio_time - last_audio_time;
            last_audio_time += elapsed_audio;

            bool left_cond = left_btn && !left_last;
            bool right_cond = right_btn && !right_last;
            if (left_last != left_btn || right_last != right_btn) {
                last_mouse_btn2 = last_mouse_btn;
                last_mouse_btn = mouse_down_btn;
                mouse_down_btn = 0;
                if (left_btn) mouse_down_btn |= 1u;
                if (right_btn) mouse_down_btn |= 2u;
            }

            size_t min_lo = 0, min_hi = 0;
            find_minimal_window(m, audio_time, &min_lo, &min_hi);

            int press_count = (left_cond ? 1 : 0) + (right_cond ? 1 : 0);
            if (press_count > 0) {
                game_down = true;
                for (int p = 0; p < press_count; p++) {
                    if (out->failed) break;
                    int found = -1;
                    for (size_t i = min_lo; i < min_hi; i++) {
                        const HitObject *o = &m->objects[i];
                        if (o->start_time - m->preempt <= audio_time &&
                            o->start_time + m->hw50 >= audio_time &&
                            !o->is_hit &&
                            vec_dist_sq(cursor, o->pos) <= m->radius * m->radius) {
                            found = (int)i;
                            break;
                        }
                    }
                    if (found < 0) continue;
                    HitObject *fo = &m->objects[found];

                    /* CheckClickAction */
                    int action = 2;
                    if (fo->kind == OBJ_CIRCLE && (size_t)found > min_lo) {
                        const HitObject *prev = &m->objects[found - 1];
                        if (prev->stack_count > 0 && obj_is_visible(m, prev, audio_time) && !prev->is_hit) {
                            action = 0;
                        }
                    }
                    if (action == 2) {
                        for (size_t i = min_lo; i < min_hi; i++) {
                            const HitObject *item = &m->objects[i];
                            if (!item->is_hit) {
                                if ((int)i == found) break;
                                if (item->end_time + 3 < fo->start_time) {
                                    action = 1;
                                    break;
                                }
                            }
                        }
                    }
                    if (action == 2 && abs(fo->start_time - audio_time) >= 400) {
                        action = 1;
                    }
                    if (action != 2) continue;

                    if (fo->kind == OBJ_CIRCLE) {
                        int hv = score_circle(m, fo, audio_time);
                        hit_object_dispatch(out, m, (size_t)found, hv);
                    } else if (fo->kind == OBJ_SLIDER && !fo->head_is_hit) {
                        int hv = score_slider_head(m, fo, audio_time);
                        if (hv > 0) {
                            active_idx = found;
                            sim_increase_score_hit(out, HIT_SLIDER_REPEAT, true, true);
                        } else {
                            sim_increase_score_hit(out, HIT_MISS_HP_ONLY, true, true);
                        }
                    }
                }
            }

            if (!left_btn && !right_btn && game_down) {
                game_down = false;
            }

            /* UpdateActive */
            active_idx = -1;
            if (!out->failed) {
                for (size_t i = min_lo; i < min_hi; i++) {
                    const HitObject *o = &m->objects[i];
                    if (o->start_time != o->end_time &&
                        o->start_time <= audio_time &&
                        (o->end_time >= audio_time || !o->is_hit)) {
                        active_idx = (int)i;
                        break;
                    }
                }
            }
            is_spin = (active_idx >= 0 && m->objects[active_idx].kind == OBJ_SPINNER);

            /* Ruleset.UpdateScoring */
            if (!out->failed && scorable && (!has_last_scoring_time || last_scoring_time <= audio_time)) {
                has_last_scoring_time = true;
                last_scoring_time = audio_time;
                if (active_idx >= 0) {
                    HitObject *ao = &m->objects[active_idx];
                    int ev = HIT_IGNORE;
                    if (ao->kind == OBJ_SLIDER) {
                        ev = slider_get_score_points(
                            m, ao, audio_time, cursor, game_down,
                            left_cond, right_cond, mouse_down_btn, last_mouse_btn, last_mouse_btn2
                        );
                    } else if (ao->kind == OBJ_SPINNER) {
                        ev = spinner_get_score_points(
                            ao, audio_time, last_scorable_time, scorable,
                            cursor, left_btn, right_btn, mods, out->use_old_spinner
                        );
                    }
                    if (ev != HIT_IGNORE) {
                        sim_increase_score_hit(out, ev, ao->kind == OBJ_SLIDER, true);
                    }
                }
            }

            /* HitObjectManager.UpdateHitObjects */
            if (!out->failed) {
                for (size_t i = min_lo; i < min_hi; i++) {
                    HitObject *o = &m->objects[i];
                    if (o->kind == OBJ_SPINNER) {
                        spinner_update(o, audio_time, elapsed_audio, mods);
                    }
                    if (!scorable) continue;
                    if (o->kind == OBJ_SLIDER) {
                        if (o->start_time + m->hw50 < audio_time && !o->head_is_hit) {
                            int hv = score_slider_head(m, o, audio_time);
                            sim_increase_score_hit(out, hv, true, true);
                        }
                        if (o->end_time <= audio_time && !o->is_hit) {
                            int hv = score_slider_end(out, o);
                            hit_object_dispatch(out, m, i, hv);
                        }
                    } else if (o->kind == OBJ_SPINNER) {
                        if (o->end_time < audio_time && !o->is_hit) {
                            int hv = score_spinner_end(out, o);
                            hit_object_dispatch(out, m, i, hv);
                        }
                    } else {
                        if (o->end_time + m->hw50 < audio_time && !o->is_hit) {
                            int hv = score_circle(m, o, audio_time);
                            hit_object_dispatch(out, m, i, hv);
                        }
                    }
                }
            }

            /* Break tracking & passive HP drain */
            bool in_break = false;
            while (br_idx < m->break_count && m->breaks[br_idx].end_time < audio_time) {
                br_idx++;
            }
            if (br_idx < m->break_count &&
                audio_time >= m->breaks[br_idx].start_time &&
                audio_time <= m->breaks[br_idx].end_time) {
                in_break = true;
                resume_after_break = audio_time;
            }
            if (resume_after_break >= 0) {
                for (size_t i = min_lo; i < min_hi; i++) {
                    if (m->objects[i].start_time <= audio_time && m->objects[i].start_time >= resume_after_break) {
                        resume_after_break = -1;
                        break;
                    }
                }
            }
            bool early_stop = true;
            if (m->version >= 8 && br_idx < m->break_count && audio_time <= m->breaks[br_idx].start_time) {
                early_stop = true;
            }
            bool drain_time = !in_break &&
                              resume_after_break < 0 &&
                              early_stop &&
                              audio_time >= m->objects[0].start_time - m->preempt &&
                              audio_time <= m->objects[m->obj_count - 1].end_time;
            if (drain_time && audio_time > time_last_frame) {
                double scale = is_spin ? 0.25 : 1.0;
                sim_hp_dec(out, out->hp_drop_rate * (double)(audio_time - time_last_frame) * scale);
            }
            if ((mods & MOD_SD) && out->count_miss > 0) {
                out->hp = 0.0;
                out->hp_uncapped = 0.0;
            }
            time_last_frame = audio_time;

            left_last = left_btn;
            right_last = right_btn;
            if (scorable) last_scorable_time = audio_time;

            if (out->v1_overflow && !out->use_v2) {
                snprintf(err, err_sz, "V1_SCORE_OVERFLOW");
                return false;
            }
        } while (need_more && sub_iter++ < 30 && !out->failed);

        if (out->failed) break;

        if (replay_idx < frames->count - 1) {
            host_time = frames->items[replay_idx + 1].time;
            if (host_time < last_audio_time) {
                /* Keep host clock monotonic if a replay has a backward timestamp jump */
                host_time = last_audio_time;
                replay_idx++;
            }
        } else {
            host_time += 16;
        }
    }

    int total_judged = out->count300 + out->count100 + out->count50 + out->count_miss;
    if (!out->failed && (size_t)total_judged != m->obj_count) {
        snprintf(err, err_sz, "incomplete replay: %d of %zu judgements", total_judged, m->obj_count);
        return false;
    }
    return true;
}

#ifdef _WIN32
static char *read_file_bounded_w(const wchar_t *path, size_t max_bytes, size_t *out_len) {
    HANDLE h = CreateFileW(
        path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL
    );
    if (h == INVALID_HANDLE_VALUE) return NULL;
    LARGE_INTEGER sz;
    if (!GetFileSizeEx(h, &sz) || sz.QuadPart < 0 || (uint64_t)sz.QuadPart > (uint64_t)max_bytes) {
        CloseHandle(h);
        return NULL;
    }
    size_t total = (size_t)sz.QuadPart;
    char *buf = (char *)xmalloc(total + 1);
    size_t done = 0;
    while (done < total) {
        DWORD chunk = (total - done > 0x40000000u) ? 0x40000000u : (DWORD)(total - done);
        DWORD got = 0;
        if (!ReadFile(h, buf + done, chunk, &got, NULL) || got == 0) {
            free(buf);
            CloseHandle(h);
            return NULL;
        }
        done += (size_t)got;
    }
    CloseHandle(h);
    buf[done] = '\0';
    *out_len = done;
    return buf;
}

static bool wstr_to_ascii(const wchar_t *src, char *dst, size_t cap) {
    size_t i = 0;
    while (src[i] != L'\0') {
        if ((unsigned int)src[i] >= 0x80u || i + 1 >= cap) return false;
        dst[i] = (char)src[i];
        i++;
    }
    dst[i] = '\0';
    return true;
}
#else
static char *read_file_bounded(const char *path, size_t max_bytes, size_t *out_len) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return NULL;
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return NULL;
    }
    long sz = ftell(fp);
    if (sz < 0 || (size_t)sz > max_bytes) {
        fclose(fp);
        return NULL;
    }
    rewind(fp);
    char *buf = (char *)xmalloc((size_t)sz + 1);
    size_t got = fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    if (got != (size_t)sz) {
        free(buf);
        return NULL;
    }
    buf[got] = '\0';
    *out_len = got;
    return buf;
}
#endif

static char *read_stdin_bounded(size_t max_bytes, size_t *out_len) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    size_t cap = 65536;
    size_t len = 0;
    char *buf = (char *)xmalloc(cap + 1);
    for (;;) {
        if (len == cap) {
            if (cap >= max_bytes) {
                free(buf);
                return NULL;
            }
            cap = (cap * 2 > max_bytes) ? max_bytes : cap * 2;
            buf = (char *)xrealloc(buf, cap + 1);
        }
        size_t got = fread(buf + len, 1, cap - len, stdin);
        len += got;
        if (got == 0) {
            if (ferror(stdin)) {
                free(buf);
                return NULL;
            }
            break;
        }
    }
    buf[len] = '\0';
    *out_len = len;
    return buf;
}

static bool hex_eq_ci(const char *a, const char *b) {
    if (strlen(a) != 32 || strlen(b) != 32) return false;
    for (int i = 0; i < 32; i++) {
        if (tolower((unsigned char)a[i]) != tolower((unsigned char)b[i])) return false;
    }
    return true;
}

static int run_cli(char *map_buf, size_t map_len, const char *expected_md5, const char *mods_arg, const char *ver_arg) {
    char *endp = NULL;
    unsigned long mods_ul = strtoul(mods_arg, &endp, 10);
    if (!mods_arg[0] || *endp != '\0' || mods_ul > 0xfffffffful) {
        free(map_buf);
        fprintf(stderr, "invalid mods argument\n");
        return 1;
    }
    uint32_t mods = (uint32_t)mods_ul;

    long ver_l = strtol(ver_arg, &endp, 10);
    if (!ver_arg[0] || *endp != '\0' || ver_l < 20140721 || ver_l >= 30000000) {
        free(map_buf);
        fprintf(stderr, "unsupported Stable version\n");
        return 1;
    }
    int version = (int)ver_l;

    if ((mods & ~ALLOWED_MODS) != 0 ||
        ((mods & MOD_NC) && !(mods & MOD_DT)) ||
        ((mods & MOD_PF) && !(mods & MOD_SD)) ||
        ((mods & MOD_EZ) && (mods & MOD_HR)) ||
        ((mods & MOD_HT) && (mods & MOD_DT)) ||
        ((mods & MOD_NF) && (mods & MOD_SD))) {
        free(map_buf);
        fprintf(stderr, "unsupported or incompatible Stable mods: 0x%x\n", mods);
        return 1;
    }

    char actual_md5[33];
    md5_hex((const uint8_t *)map_buf, map_len, actual_md5);
    if (!hex_eq_ci(actual_md5, expected_md5)) {
        free(map_buf);
        fprintf(stderr, "beatmap MD5 mismatch\n");
        return 1;
    }

    size_t frame_len = 0;
    char *frame_buf = read_stdin_bounded(MAX_FRAME_BYTES, &frame_len);
    if (!frame_buf) {
        free(map_buf);
        fprintf(stderr, "could not read replay frames or frame block too large\n");
        return 1;
    }

    Beatmap map;
    char err[256] = { 0 };
    if (!parse_beatmap(map_buf, mods, &map, err, sizeof(err))) {
        free(map_buf);
        free(frame_buf);
        map_free(&map);
        fprintf(stderr, "%s\n", err[0] ? err : "failed to parse beatmap");
        return 1;
    }
    free(map_buf);

    apply_stacking(&map);

    FrameList frames;
    if (!parse_frames(frame_buf, &frames, err, sizeof(err))) {
        free(frame_buf);
        map_free(&map);
        fprintf(stderr, "%s\n", err[0] ? err : "failed to parse replay frames");
        return 1;
    }
    free(frame_buf);

    SimScore res;
    bool ok = simulate_replay(&map, &frames, mods, version, &res, err, sizeof(err));
    free(frames.items);
    if (!ok) {
        map_free(&map);
        fprintf(stderr, "%s\n", err[0] ? err : "simulation failed");
        return 1;
    }

    int64_t final_score = res.use_v2 ? sim_total_score_v2(&res) : res.score_v1;
    if (final_score > (int64_t)INT_MAX) {
        map_free(&map);
        fprintf(stderr, "%s\n", res.use_v2 ? "ScoreV2 score overflow" : "V1_SCORE_OVERFLOW");
        return 1;
    }
    int total_hits = res.count300 + res.count100 + res.count50 + res.count_miss;
    double accuracy = total_hits > 0
                          ? (double)(res.count50 * 50 + res.count100 * 100 + res.count300 * 300) / (double)(total_hits * 300)
                          : 1.0;
    bool perfect = (res.total_hits_possible - res.max_combo) <= 0;

    printf("{\"Score\":{\"Count300\":%d,\"Count100\":%d,\"Count50\":%d,\"CountGeki\":%d,"
           "\"CountKatu\":%d,\"CountMiss\":%d,\"Score\":%lld,\"Combo\":%d,"
           "\"PerfectCombo\":%s,\"Accuracy\":%.10f},\"Failed\":%s,\"Objects\":%zu,\"Spinners\":%d}\n",
           res.count300, res.count100, res.count50, res.count_geki,
           res.count_katu, res.count_miss, (long long)final_score, res.max_combo,
           perfect ? "true" : "false", accuracy,
           res.failed ? "true" : "false", map.obj_count, map.spinner_count);

    map_free(&map);
    return 0;
}

#ifdef _WIN32
int wmain(int argc, wchar_t **argv) {
    if (argc != 5) {
        fprintf(stderr, "usage: stable-engine MAP.osu MD5 MODS STABLE_VERSION < decompressed-frames\n");
        return 1;
    }
    char md5_arg[64], mods_arg[64], ver_arg[64];
    if (!wstr_to_ascii(argv[2], md5_arg, sizeof(md5_arg)) ||
        !wstr_to_ascii(argv[3], mods_arg, sizeof(mods_arg)) ||
        !wstr_to_ascii(argv[4], ver_arg, sizeof(ver_arg))) {
        fprintf(stderr, "invalid command-line arguments\n");
        return 1;
    }
    size_t map_len = 0;
    char *map_buf = read_file_bounded_w(argv[1], MAX_MAP_BYTES, &map_len);
    if (!map_buf) {
        fprintf(stderr, "could not read beatmap or beatmap too large\n");
        return 1;
    }
    return run_cli(map_buf, map_len, md5_arg, mods_arg, ver_arg);
}
#else
int main(int argc, char **argv) {
    if (argc != 5) {
        fprintf(stderr, "usage: stable-engine MAP.osu MD5 MODS STABLE_VERSION < decompressed-frames\n");
        return 1;
    }
    size_t map_len = 0;
    char *map_buf = read_file_bounded(argv[1], MAX_MAP_BYTES, &map_len);
    if (!map_buf) {
        fprintf(stderr, "could not read beatmap or beatmap too large\n");
        return 1;
    }
    return run_cli(map_buf, map_len, argv[2], argv[3], argv[4]);
}
#endif
