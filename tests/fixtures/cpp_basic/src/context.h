#pragma once

struct RayTracingResources {
    void buildBlas(int count);
};

struct RenderSettings {
    int samples() const;
};

class VulkanContext {
public:
    RayTracingResources& rt();
    RenderSettings& settings();
    void buildAll();

private:
    RayTracingResources rt_;
    RenderSettings settings_;
};
