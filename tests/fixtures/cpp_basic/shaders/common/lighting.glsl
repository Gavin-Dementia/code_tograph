// shared lighting helpers, #include'd by stage files

float lum(vec3 c) {
    return dot(c, vec3(0.2126, 0.7152, 0.0722));
}

float lum(vec3 c, float w) {
    return lum(c) * w;
}

// @math[lambert-term] Lambert cosine term:
//   \max(n \cdot l, 0)
float lambert(vec3 n, vec3 l) {
    return max(dot(normalize(n), normalize(l)), 0.0);
}
