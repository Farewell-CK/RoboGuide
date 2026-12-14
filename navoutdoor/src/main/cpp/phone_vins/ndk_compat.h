#pragma once
#include <alloca.h>
#include <cstring>
#ifndef strdupa
#define strdupa(value) __extension__ ({ \
    const char* source = (value); \
    const std::size_t size = std::strlen(source) + 1; \
    char* copy = static_cast<char*>(alloca(size)); \
    std::memcpy(copy, source, size); \
    copy; \
})
#endif
