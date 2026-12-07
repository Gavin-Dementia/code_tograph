#version 450
#extension GL_GOOGLE_include_directive : require

#include "common/lighting.glsl"

layout(location = 0) in vec3 inNormal;
layout(location = 0) out vec4 outColor;

vec3 tonemap(vec3 c) {
    return c / (c + vec3(1.0));
}

void main() {
    vec3 c = tonemap(vec3(lambert(inNormal, vec3(0.0, 1.0, 0.0))));
    outColor = vec4(c, lum(c, 0.5));
}
