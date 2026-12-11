/* SPDX-License-Identifier: MIT */
/*
 * ReMatching remeshing - plain C API of the native library.
 *
 * The API uses only C types, so the library does not depend on the Python
 * version and can be loaded with ctypes by any Blender release.
 *
 * Arrays are row-major and contiguous:
 *   vertices     n_vertices x 3 doubles
 *   faces        n_faces x 3 int64 vertex indices (triangles)
 *   corner_rows  n_faces x row_width int64 (optional, may be NULL); every
 *                output triangle receives the row of the input triangle it
 *                comes from, rotated together with its corners when
 *                row_width == 3.
 *
 * Result:
 *   vertices     n_out_vertices x 3 doubles
 *   faces        n_out_faces x 3 int64
 *   corner_rows  n_out_faces x row_width int64
 *   recipe_idx   n_out_vertices x 3 int64 input vertex indices
 *   recipe_w     n_out_vertices x 3 doubles; output vertex i is
 *                sum_k recipe_w[i][k] * input_vertex[recipe_idx[i][k]]
 */
#ifndef REMATCHING_H
#define REMATCHING_H

#include <stdint.h>

#if defined(_WIN32)
#  if defined(RM_BUILD_LIBRARY)
#    define RM_API __declspec(dllexport)
#  else
#    define RM_API __declspec(dllimport)
#  endif
#else
#  define RM_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* Version of this C API; bumped on any incompatible change. */
#define RM_API_VERSION 1

typedef struct rm_result rm_result;

/* Progress callback, value in [0, 1]. */
typedef void (*rm_progress_fn)(double progress, void *user_data);

RM_API int32_t rm_api_version(void);

/* Returns NULL on failure, with a message written into error (if given). */
RM_API rm_result *rm_remesh(const double *vertices, int64_t n_vertices,
                            const int64_t *faces, int64_t n_faces,
                            const int64_t *corner_rows, int32_t row_width,
                            int64_t num_samples,
                            int32_t resample,
                            int32_t clean_small_components,
                            double area_fraction,
                            double isophotic_weight,
                            int32_t max_flat_union_iterations,
                            uint32_t seed,
                            rm_progress_fn progress, void *user_data,
                            char *error, int32_t error_size);

RM_API void rm_result_sizes(const rm_result *result,
                            int64_t *n_out_vertices, int64_t *n_out_faces,
                            int64_t *num_samples, int64_t *iterations,
                            int32_t *row_width);

/* Copy the result into caller-allocated arrays (any pointer may be NULL). */
RM_API void rm_result_copy(const rm_result *result,
                           double *vertices, int64_t *faces,
                           int64_t *corner_rows,
                           int64_t *recipe_idx, double *recipe_w);

RM_API void rm_result_free(rm_result *result);

#ifdef __cplusplus
}
#endif

#endif /* REMATCHING_H */
