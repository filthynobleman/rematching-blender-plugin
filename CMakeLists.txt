# SPDX-License-Identifier: MIT
#
# Builds the native library and packages the Blender extension for the host
# platform:
#
#   cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
#   cmake --build build --config Release
#
# Result: build/rematching_remesh-<version>-<platform>.zip, installable with
# Blender > Preferences > Get Extensions > Install from Disk.
#
# Supported hosts: Windows (MSVC, x64/arm64), Linux (GCC/Clang, x64/arm64),
# macOS (Apple Clang, arm64/x64).

cmake_minimum_required(VERSION 3.20)

project(ReMatchingRemesh VERSION 0.2.0 LANGUAGES CXX)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

if(APPLE AND NOT CMAKE_OSX_DEPLOYMENT_TARGET)
    set(CMAKE_OSX_DEPLOYMENT_TARGET "11.0" CACHE STRING "Minimum macOS version" FORCE)
endif()

# -----------------------------------------------------------------------------
#   Native library (plain C API, no dependency besides the C++ standard library)
# -----------------------------------------------------------------------------

add_library(rematching_native SHARED
    native/src/remesh.cpp
    native/src/diskify.cpp
    native/src/c_api.cpp)
target_include_directories(rematching_native PRIVATE native/include native/src)
target_compile_definitions(rematching_native PRIVATE RM_BUILD_LIBRARY)
set_target_properties(rematching_native PROPERTIES
    CXX_STANDARD 17
    CXX_STANDARD_REQUIRED ON
    CXX_EXTENSIONS OFF
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN ON
    POSITION_INDEPENDENT_CODE ON)

if(WIN32)
    # rematching_native.dll on every Windows toolchain
    set_target_properties(rematching_native PROPERTIES PREFIX "")
endif()

if(MSVC)
    # Static runtime: the DLL depends on system libraries only.
    set_property(TARGET rematching_native PROPERTY
        MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
    # Results must be bit-identical to the Python fallback: /fp:precise does
    # not contract into FMA nor reassociate.
    target_compile_options(rematching_native PRIVATE /W4 /fp:precise /EHsc /utf-8)
else()
    target_compile_options(rematching_native PRIVATE -Wall -Wextra -ffp-contract=off -fno-fast-math)
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        # Do not depend on the libstdc++ shipped by the distribution.
        target_link_options(rematching_native PRIVATE -static-libstdc++ -static-libgcc)
    endif()
endif()

# -----------------------------------------------------------------------------
#   Host platform tag (Blender extension "platforms")
# -----------------------------------------------------------------------------

if(APPLE AND CMAKE_OSX_ARCHITECTURES)
    list(GET CMAKE_OSX_ARCHITECTURES 0 _rm_arch)
elseif(CMAKE_GENERATOR_PLATFORM)
    set(_rm_arch "${CMAKE_GENERATOR_PLATFORM}")
else()
    set(_rm_arch "${CMAKE_SYSTEM_PROCESSOR}")
endif()
string(TOLOWER "${_rm_arch}" _rm_arch)
if(_rm_arch MATCHES "^(arm64|aarch64)$")
    set(_rm_arch "arm64")
elseif(_rm_arch MATCHES "^(x86_64|amd64|x64)$")
    set(_rm_arch "x64")
else()
    message(FATAL_ERROR "Unsupported architecture '${_rm_arch}' (Blender supports x64 and arm64)")
endif()

if(WIN32)
    set(_rm_os "windows")
elseif(APPLE)
    set(_rm_os "macos")
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    set(_rm_os "linux")
else()
    message(FATAL_ERROR "Unsupported system '${CMAKE_SYSTEM_NAME}'")
endif()

set(RM_PLATFORM "${_rm_os}-${_rm_arch}" CACHE STRING "Blender extension platform tag")
message(STATUS "ReMatching Remesh ${PROJECT_VERSION} for ${RM_PLATFORM}")

# -----------------------------------------------------------------------------
#   Extension package
# -----------------------------------------------------------------------------

set(RM_ADDON_SRC "${CMAKE_CURRENT_SOURCE_DIR}/addon/rematching_remesh")
set(RM_STAGE "${CMAKE_CURRENT_BINARY_DIR}/stage/rematching_remesh")
string(REPLACE "-" "_" _rm_platform_file "${RM_PLATFORM}")
set(RM_ZIP "${CMAKE_CURRENT_BINARY_DIR}/rematching_remesh-${PROJECT_VERSION}-${_rm_platform_file}.zip")

set(RM_VERSION "${PROJECT_VERSION}")
set(RM_PLATFORMS "\"${RM_PLATFORM}\"")
configure_file("${RM_ADDON_SRC}/blender_manifest.toml.in"
               "${CMAKE_CURRENT_BINARY_DIR}/blender_manifest.toml" @ONLY)

set(RM_PY_FILES __init__.py core_py.py diskify_py.py engine.py modifier.py native.py)
set(_rm_py_src "")
foreach(f IN LISTS RM_PY_FILES)
    list(APPEND _rm_py_src "${RM_ADDON_SRC}/${f}")
endforeach()

add_custom_command(
    OUTPUT "${RM_ZIP}"
    COMMAND ${CMAKE_COMMAND} -E rm -rf "${RM_STAGE}"
    COMMAND ${CMAKE_COMMAND} -E make_directory "${RM_STAGE}/lib" "${RM_STAGE}/assets"
    COMMAND ${CMAKE_COMMAND} -E copy ${_rm_py_src} "${RM_STAGE}/"
    COMMAND ${CMAKE_COMMAND} -E copy "${RM_ADDON_SRC}/assets/nodes.blend" "${RM_STAGE}/assets/"
    COMMAND ${CMAKE_COMMAND} -E copy "${CMAKE_CURRENT_BINARY_DIR}/blender_manifest.toml" "${RM_STAGE}/"
    COMMAND ${CMAKE_COMMAND} -E copy "${CMAKE_CURRENT_SOURCE_DIR}/LICENSE" "${RM_STAGE}/"
    COMMAND ${CMAKE_COMMAND} -E copy "$<TARGET_FILE:rematching_native>" "${RM_STAGE}/lib/"
    COMMAND ${CMAKE_COMMAND} -E rm -f "${RM_ZIP}"
    COMMAND ${CMAKE_COMMAND} -E chdir "${RM_STAGE}"
            ${CMAKE_COMMAND} -E tar cf "${RM_ZIP}" --format=zip --
            blender_manifest.toml LICENSE ${RM_PY_FILES} assets lib
    DEPENDS rematching_native ${_rm_py_src}
            "${RM_ADDON_SRC}/assets/nodes.blend"
            "${CMAKE_CURRENT_BINARY_DIR}/blender_manifest.toml"
            "${CMAKE_CURRENT_SOURCE_DIR}/LICENSE"
    COMMENT "Packaging ${RM_ZIP}"
    VERBATIM)
add_custom_target(rematching_package ALL DEPENDS "${RM_ZIP}")

# Copy the library next to the add-on sources, for development and tests.
add_custom_target(rematching_dev
    COMMAND ${CMAKE_COMMAND} -E make_directory "${RM_ADDON_SRC}/lib"
    COMMAND ${CMAKE_COMMAND} -E copy "$<TARGET_FILE:rematching_native>" "${RM_ADDON_SRC}/lib/"
    DEPENDS rematching_native
    COMMENT "Copying the native library into addon/rematching_remesh/lib"
    VERBATIM)

install(DIRECTORY "${RM_STAGE}/" DESTINATION rematching_remesh)

# -----------------------------------------------------------------------------
#   Tests (optional, need Python 3 with NumPy)
# -----------------------------------------------------------------------------

include(CTest)
if(BUILD_TESTING)
    find_package(Python3 COMPONENTS Interpreter)
    if(Python3_FOUND)
        add_test(NAME parity_native_python
                 COMMAND Python3::Interpreter "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_parity.py"
                         --quick --lib "$<TARGET_FILE:rematching_native>")
    endif()
endif()
