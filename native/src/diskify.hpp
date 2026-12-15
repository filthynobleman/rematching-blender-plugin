// SPDX-License-Identifier: MIT
// Internal C++ interface of the native Diskify cut.
#pragma once

#include <cstdint>
#include <vector>

namespace rm {

struct DiskifyParams {
    int64_t num_samples = 5;
    int64_t sub_samples = 5;
    double isophotic_weight = 0.0;
    int32_t cut_metric = 0;              // 0: boundary length, 1: angular
    uint32_t seed = 0;
    void (*progress)(double, void *) = nullptr;
    void *user_data = nullptr;
};

struct DiskifyResult {
    std::vector<int64_t> corner_ids;     // output vertex of every face corner, in input order
    std::vector<int64_t> output_source;  // input vertex of every output vertex
    int64_t num_regions = 0;
    int64_t num_cut_edges = 0;
    bool was_disk = false;
};

// Faces: face_vertices lists the vertices of every face, face_sizes their
// counts (nullptr: all triangles). Throws std::exception on invalid input.
DiskifyResult diskify(const double *vertices, int64_t n_vertices, const int64_t *face_vertices,
                      const int64_t *face_sizes, int64_t n_faces, const DiskifyParams &params);

}  // namespace rm
