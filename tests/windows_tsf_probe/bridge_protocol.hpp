#pragma once

#include <windows.h>

inline constexpr CLSID DictateSpeechClass = {
    0xcda7c04f, 0x792d, 0x4cbd, {0xac, 0x18, 0x58, 0xe1, 0x31, 0xa2, 0xaf, 0x3a},
};
inline constexpr GUID DictateSpeechProfile = {
    0x86876e19, 0xc50e, 0x4385, {0xb3, 0x34, 0x71, 0xd1, 0x24, 0x8f, 0x20, 0x6e},
};

enum class Command : DWORD { begin = 1, revise, commit, detach };

// Private, ephemeral channel used only by the cross-process test fixture.
// Publish a request with InterlockedExchange after populating its fields.
// Read its result only once `reply` matches the request number.
struct BridgeFrame {
    volatile LONG request;
    volatile LONG reply;
    DWORD targetThread;
    DWORD targetProcess;
    UINT_PTR targetWindow;
    Command command;
    DWORD characters;
    HRESULT result;
    wchar_t transcript[4096];
    // Test host inspection. The text service never reads these fields.
    volatile LONG hostReady;
    volatile LONG hostRequest;
    volatile LONG hostReply;
    DWORD hostAction;
    HRESULT comActivation;
    HRESULT profileActivation;
    HRESULT legacyActivation;
    HRESULT sessionActivation;
    HRESULT profileInfo;
    DWORD profileFlags;
    LANGID hostLanguage;
    wchar_t firstField[256];
    wchar_t secondField[256];
};
