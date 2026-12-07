#pragma once
#include "context.h"

struct FrameGraph {
    template <typename F>
    void addPass(const char* name, F fn) { fn(); }
};

class Buffer {
public:
    void create(int size);
    void create(float scale);
};

class FrameRenderer {
public:
    void init(FrameGraph& graph, VulkanContext* context);
    void drawShadows();
private:
    Buffer buffer_;
};
