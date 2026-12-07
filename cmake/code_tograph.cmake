# code_tograph CMake hook.
#
# In the target project's CMakeLists.txt, only when asked for:
#
#   if(CODE_TOGRAPH_DIR)
#       include(${CODE_TOGRAPH_DIR}/cmake/code_tograph.cmake)
#       code_tograph_add_target(
#           VAULT     ${CODE_TOGRAPH_VAULT}
#           TARGETS   app                      # built before the graph is made
#           GLSL_DIRS ${CMAKE_SOURCE_DIR}/shaders)
#   endif()
#
# Then: cmake --build <dir> --target code_tograph
# With AUTO ON the graph is refreshed on every build; a code_tograph failure
# is then only a warning and never fails the build.
#
# Options of code_tograph_add_target():
#   VAULT <dir>          output vault (required)
#   TARGETS <t>...       targets to build first (normally the executable)
#   GLSL_DIRS <dir>...   shader source dirs (--glsl)
#   ONLY <path>...       restrict to project sub-trees (--only)
#   EXTRA_ARGS <arg>...  more arguments for python -m code_tograph
#   PYTHON <exe>         interpreter; default: CODE_TOGRAPH_PYTHON, then
#                        code_tograph's own .venv, then Python3 from PATH
#   AUTO ON|OFF          run as part of ALL (default OFF)

include_guard(GLOBAL)

# The directory of this file, captured at include time (inside the function
# CMAKE_CURRENT_LIST_DIR would be the caller's).
get_filename_component(_CODE_TOGRAPH_ROOT "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)

function(code_tograph_add_target)
    cmake_parse_arguments(CG "" "VAULT;PYTHON;AUTO" "TARGETS;GLSL_DIRS;ONLY;EXTRA_ARGS" ${ARGN})

    if(NOT CG_VAULT)
        message(FATAL_ERROR "code_tograph_add_target: VAULT <dir> is required")
    endif()
    if(NOT CMAKE_EXPORT_COMPILE_COMMANDS)
        message(FATAL_ERROR
            "code_tograph needs compile_commands.json. Add\n"
            "    set(CMAKE_EXPORT_COMPILE_COMMANDS ON)\n"
            "near the top of CMakeLists.txt (or configure with "
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON).")
    endif()
    if(CMAKE_GENERATOR MATCHES "Visual Studio|Xcode")
        message(FATAL_ERROR
            "code_tograph: the '${CMAKE_GENERATOR}' generator does not write "
            "compile_commands.json. Use Ninja or Makefiles (e.g. -G Ninja).")
    endif()

    # interpreter
    set(_py "${CG_PYTHON}")
    if(NOT _py AND CODE_TOGRAPH_PYTHON)
        set(_py "${CODE_TOGRAPH_PYTHON}")
    endif()
    if(NOT _py)
        foreach(_cand "${_CODE_TOGRAPH_ROOT}/.venv/Scripts/python.exe" "${_CODE_TOGRAPH_ROOT}/.venv/bin/python")
            if(EXISTS "${_cand}")
                set(_py "${_cand}")
                break()
            endif()
        endforeach()
    endif()
    if(NOT _py)
        find_package(Python3 3.12 COMPONENTS Interpreter)
        if(NOT Python3_Interpreter_FOUND)
            message(FATAL_ERROR "code_tograph: no Python 3.12 found; set CODE_TOGRAPH_PYTHON")
        endif()
        set(_py "${Python3_EXECUTABLE}")
    endif()

    set(_args --build-dir "${CMAKE_BINARY_DIR}" --root "${CMAKE_SOURCE_DIR}" --vault "${CG_VAULT}")
    foreach(_d IN LISTS CG_GLSL_DIRS)
        list(APPEND _args --glsl "${_d}")
    endforeach()
    foreach(_o IN LISTS CG_ONLY)
        list(APPEND _args --only "${_o}")
    endforeach()
    list(APPEND _args ${CG_EXTRA_ARGS})

    set(_all "")
    if(CG_AUTO)
        set(_all ALL)
        list(APPEND _args --warn-only)
    endif()

    add_custom_target(code_tograph ${_all}
        COMMAND "${CMAKE_COMMAND}" -E env "PYTHONPATH=${_CODE_TOGRAPH_ROOT}"
                "${_py}" -m code_tograph ${_args}
        WORKING_DIRECTORY "${CMAKE_BINARY_DIR}"
        COMMENT "code_tograph: refreshing ${CG_VAULT}"
        USES_TERMINAL
        VERBATIM)
    if(CG_TARGETS)
        add_dependencies(code_tograph ${CG_TARGETS})
    endif()
    message(STATUS "code_tograph: target 'code_tograph' -> ${CG_VAULT} (python: ${_py})")
endfunction()
