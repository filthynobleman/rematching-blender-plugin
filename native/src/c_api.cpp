// SPDX-License-Identifier: MIT
// Plain C API of the native library (see include/rematching/rematching.h).
#ifndef RM_BUILD_LIBRARY
#define RM_BUILD_LIBRARY
#endif
#include "rematching/rematching.h"

#include <cstdio>
#include <cstring>
#include <exception>
#include <new>

#include "remesh.hpp"
#include "diskify.hpp"

struct rm_result {
    rm::Result r;
};

struct rm_diskify_result {
    rm::DiskifyResult r;
};

static void write_error(char *error, int32_t size, const char *msg) {
    if (error == nullptr || size <= 0) return;
    std::snprintf(error, static_cast<size_t>(size), "%s", msg);
}

extern "C" {

RM_API int32_t rm_api_version(void) { return RM_API_VERSION; }

RM_API rm_result *rm_remesh(const double *vertices, int64_t n_vertices,
                            const int64_t *faces, int64_t n_faces,
                            const int64_t *corner_rows, int32_t row_width,
                            int64_t num_samples, int32_t resample,
                            int32_t clean_small_components, double area_fraction,
                            double isophotic_weight, int32_t max_flat_union_iterations,
                            uint32_t seed, rm_progress_fn progress, void *user_data,
                            char *error, int32_t error_size) {
    write_error(error, error_size, "");
    if ((vertices == nullptr && n_vertices > 0) || (faces == nullptr && n_faces > 0)) {
        write_error(error, error_size, "null input arrays");
        return nullptr;
    }
    try {
        rm::Params p;
        p.num_samples = num_samples;
        p.resample = resample != 0;
        p.clean_small_components = clean_small_components != 0;
        p.area_fraction = area_fraction;
        p.isophotic_weight = isophotic_weight;
        p.max_flat_union_iterations = max_flat_union_iterations;
        p.seed = seed;
        p.progress = progress;
        p.user_data = user_data;
        rm_result *res = new rm_result;
        try {
            res->r = rm::remesh(vertices, n_vertices, faces, n_faces, corner_rows, row_width, p);
        } catch (...) {
            delete res;
            throw;
        }
        return res;
    } catch (const std::bad_alloc &) {
        write_error(error, error_size, "out of memory");
    } catch (const std::exception &e) {
        write_error(error, error_size, e.what());
    } catch (...) {
        write_error(error, error_size, "unknown error");
    }
    return nullptr;
}

RM_API void rm_result_sizes(const rm_result *res, int64_t *n_out_vertices, int64_t *n_out_faces,
                            int64_t *num_samples, int64_t *iterations, int32_t *row_width) {
    if (res == nullptr) return;
    if (n_out_vertices) *n_out_vertices = static_cast<int64_t>(res->r.vertices.size() / 3);
    if (n_out_faces) *n_out_faces = static_cast<int64_t>(res->r.faces.size() / 3);
    if (num_samples) *num_samples = res->r.num_samples;
    if (iterations) *iterations = res->r.iterations;
    if (row_width) *row_width = res->r.row_width;
}

RM_API void rm_result_copy(const rm_result *res, double *vertices, int64_t *faces,
                           int64_t *corner_rows, int64_t *recipe_idx, double *recipe_w) {
    if (res == nullptr) return;
    const rm::Result &r = res->r;
    if (vertices && !r.vertices.empty()) std::memcpy(vertices, r.vertices.data(), r.vertices.size() * sizeof(double));
    if (faces && !r.faces.empty()) std::memcpy(faces, r.faces.data(), r.faces.size() * sizeof(int64_t));
    if (corner_rows && !r.corner_rows.empty()) std::memcpy(corner_rows, r.corner_rows.data(), r.corner_rows.size() * sizeof(int64_t));
    if (recipe_idx && !r.recipe_idx.empty()) std::memcpy(recipe_idx, r.recipe_idx.data(), r.recipe_idx.size() * sizeof(int64_t));
    if (recipe_w && !r.recipe_w.empty()) std::memcpy(recipe_w, r.recipe_w.data(), r.recipe_w.size() * sizeof(double));
}

RM_API void rm_result_free(rm_result *res) { delete res; }

RM_API rm_diskify_result *rm_diskify(const double *vertices, int64_t n_vertices,
                                     const int64_t *face_vertices, const int64_t *face_sizes,
                                     int64_t n_faces, int64_t num_samples, int64_t sub_samples,
                                     double isophotic_weight, int32_t cut_metric, uint32_t seed,
                                     rm_progress_fn progress, void *user_data,
                                     char *error, int32_t error_size) {
    write_error(error, error_size, "");
    if ((vertices == nullptr && n_vertices > 0) || (face_vertices == nullptr && n_faces > 0)) {
        write_error(error, error_size, "null input arrays");
        return nullptr;
    }
    try {
        rm::DiskifyParams p;
        p.num_samples = num_samples;
        p.sub_samples = sub_samples;
        p.isophotic_weight = isophotic_weight;
        p.cut_metric = cut_metric;
        p.seed = seed;
        p.progress = progress;
        p.user_data = user_data;
        rm_diskify_result *res = new rm_diskify_result;
        try {
            res->r = rm::diskify(vertices, n_vertices, face_vertices, face_sizes, n_faces, p);
        } catch (...) {
            delete res;
            throw;
        }
        return res;
    } catch (const std::bad_alloc &) {
        write_error(error, error_size, "out of memory");
    } catch (const std::exception &e) {
        write_error(error, error_size, e.what());
    } catch (...) {
        write_error(error, error_size, "unknown error");
    }
    return nullptr;
}

RM_API void rm_diskify_sizes(const rm_diskify_result *res, int64_t *n_corners, int64_t *n_out_vertices,
                             int64_t *num_regions, int64_t *num_cut_edges, int32_t *was_disk) {
    if (res == nullptr) return;
    if (n_corners) *n_corners = static_cast<int64_t>(res->r.corner_ids.size());
    if (n_out_vertices) *n_out_vertices = static_cast<int64_t>(res->r.output_source.size());
    if (num_regions) *num_regions = res->r.num_regions;
    if (num_cut_edges) *num_cut_edges = res->r.num_cut_edges;
    if (was_disk) *was_disk = res->r.was_disk ? 1 : 0;
}

RM_API void rm_diskify_copy(const rm_diskify_result *res, int64_t *corner_ids, int64_t *output_source) {
    if (res == nullptr) return;
    if (corner_ids && !res->r.corner_ids.empty())
        std::memcpy(corner_ids, res->r.corner_ids.data(), res->r.corner_ids.size() * sizeof(int64_t));
    if (output_source && !res->r.output_source.empty())
        std::memcpy(output_source, res->r.output_source.data(), res->r.output_source.size() * sizeof(int64_t));
}

RM_API void rm_diskify_free(rm_diskify_result *res) { delete res; }

}  // extern "C"
