cmake_minimum_required(VERSION 3.20)
project(cgfixture LANGUAGES CXX)
# the way a target enables it; the test for the error message turns it off
if(NOT FIXTURE_NO_EXPORT)
    set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
endif()

add_executable(app src/main.cpp src/lib.cpp)

if(CODE_TOGRAPH_DIR)
    include(${CODE_TOGRAPH_DIR}/cmake/code_tograph.cmake)
    code_tograph_add_target(VAULT ${CODE_TOGRAPH_VAULT} TARGETS app AUTO ${CODE_TOGRAPH_AUTO})
endif()
