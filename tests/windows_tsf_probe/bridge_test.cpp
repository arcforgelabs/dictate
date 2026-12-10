#include "composition.hpp"
#include "bridge_protocol.hpp"
#include <richedit.h>

#include <algorithm>
#include <bit>
#include <filesystem>
#include <iostream>
#include <iterator>

namespace {
LONG Read(volatile LONG* value) { return InterlockedCompareExchange(value, 0, 0); }

bool Await(volatile LONG* value, LONG expected) {
    const auto deadline = GetTickCount64() + 4000;
    while (GetTickCount64() < deadline) {
        if (Read(value) == expected) return true;
        Sleep(10);
    }
    return false;
}

BridgeFrame* Map(HANDLE mapping) {
    return static_cast<BridgeFrame*>(MapViewOfFile(mapping, FILE_MAP_READ | FILE_MAP_WRITE, 0, 0,
        sizeof(BridgeFrame)));
}

LANGID InputLanguage() { return LOWORD(reinterpret_cast<UINT_PTR>(GetKeyboardLayout(0))); }

bool HostedRunner() {
    wchar_t value[24]{};
    GetEnvironmentVariableW(L"RUNNER_ENVIRONMENT", value, static_cast<DWORD>(std::size(value)));
    return std::wstring_view(value) == L"github-hosted";
}

bool KeyboardProfile() {
    wchar_t mode[20]{};
    GetEnvironmentVariableW(L"DICTATE_TSF_PROOF_PROFILE", mode, static_cast<DWORD>(std::size(mode)));
    return std::wstring_view(mode) == L"keyboard";
}

HRESULT InputProfiles(ComPtr<ITfInputProcessorProfileMgr>& profiles) {
    return CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&profiles));
}

HRESULT RegisterProfile(const std::filesystem::path& directory, bool remove) {
    if (!HostedRunner()) return E_ACCESSDENIED;
    ComPtr<ITfInputProcessorProfileMgr> profiles;
    auto result = InputProfiles(profiles);
    if (FAILED(result)) return result;
    ComPtr<ITfCategoryMgr> categories;
    result = CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&categories));
    if (FAILED(result)) return result;
    wchar_t clsid[40]{};
    if (!StringFromGUID2(DictateSpeechClass, clsid, static_cast<int>(std::size(clsid)))) return E_FAIL;
    const auto clsidKey = L"Software\\Classes\\CLSID\\" + std::wstring(clsid);
    const auto serverPath = (directory / L"dictate-tsf-proof.dll").wstring();
    const auto& category = KeyboardProfile() ? GUID_TFCAT_TIP_KEYBOARD : GUID_TFCAT_TIP_SPEECH;
    const auto language = GetUserDefaultLangID();
    ComPtr<ITfInputProcessorProfiles> legacy;
    result = profiles.As(&legacy);
    if (FAILED(result)) return result;
    if (remove) {
        profiles->UnregisterProfile(DictateSpeechClass, language, DictateSpeechProfile, 0);
        categories->UnregisterCategory(DictateSpeechClass, category, DictateSpeechClass);
        legacy->Unregister(DictateSpeechClass);
        const auto deleted = RegDeleteTreeW(HKEY_CURRENT_USER, clsidKey.c_str());
        return deleted == ERROR_FILE_NOT_FOUND ? S_OK : HRESULT_FROM_WIN32(deleted);
    }
    const auto inProc = clsidKey + L"\\InprocServer32";
    HKEY server{};
    auto stored = RegCreateKeyExW(HKEY_CURRENT_USER, inProc.c_str(), 0, nullptr, 0, KEY_SET_VALUE, nullptr, &server, nullptr);
    if (stored != ERROR_SUCCESS) return HRESULT_FROM_WIN32(stored);
    stored = RegSetValueExW(server, nullptr, 0, REG_SZ, reinterpret_cast<const BYTE*>(serverPath.c_str()),
        static_cast<DWORD>((serverPath.size() + 1) * sizeof(wchar_t)));
    if (stored == ERROR_SUCCESS) {
        constexpr wchar_t threadingModel[] = L"Apartment";
        stored = RegSetValueExW(server, L"ThreadingModel", 0, REG_SZ,
            reinterpret_cast<const BYTE*>(threadingModel), sizeof(threadingModel));
    }
    RegCloseKey(server);
    if (stored != ERROR_SUCCESS) return HRESULT_FROM_WIN32(stored);
    result = legacy->Register(DictateSpeechClass);
    if (FAILED(result)) return result;
    result = categories->RegisterCategory(DictateSpeechClass, category, DictateSpeechClass);
    if (FAILED(result)) return result;
    constexpr wchar_t name[] = L"Dictate CI Text Service";
    result = profiles->RegisterProfile(DictateSpeechClass, language, DictateSpeechProfile,
        name, static_cast<ULONG>(std::size(name) - 1), serverPath.c_str(), static_cast<ULONG>(serverPath.size()),
        0, KeyboardProfile() ? GetKeyboardLayout(0) : nullptr, 0, TRUE, 0);
    if (FAILED(result)) return result;
    TF_INPUTPROCESSORPROFILE profile{};
    auto found = profiles->GetProfile(TF_PROFILETYPE_INPUTPROCESSOR, language, DictateSpeechClass,
        DictateSpeechProfile, nullptr, &profile);
    std::printf("After RegisterProfile: lookup 0x%08lx, registered language 0x%04x, input language 0x%04x\n",
        found, language, InputLanguage());
    if (FAILED(found)) {
        const auto added = legacy->AddLanguageProfile(DictateSpeechClass, language, DictateSpeechProfile,
            name, static_cast<ULONG>(std::size(name) - 1), serverPath.c_str(), static_cast<ULONG>(serverPath.size()), 0);
        found = profiles->GetProfile(TF_PROFILETYPE_INPUTPROCESSOR, language, DictateSpeechClass,
            DictateSpeechProfile, nullptr, &profile);
        std::printf("After AddLanguageProfile (0x%08lx): lookup 0x%08lx\n", added, found);
    }
    return legacy->EnableLanguageProfile(DictateSpeechClass, language, DictateSpeechProfile, TRUE);
}

void Pump() {
    MSG message;
    while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
}

int Host(const std::filesystem::path& directory, bool useProfile) {
    wchar_t channel[90]{};
    GetEnvironmentVariableW(L"DICTATE_TSF_PROOF_CHANNEL", channel, static_cast<DWORD>(std::size(channel)));
    const auto mapping = OpenFileMappingW(FILE_MAP_READ | FILE_MAP_WRITE, FALSE, channel);
    auto* frame = Map(mapping);
    if (!frame) return 1;
    const auto com = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    if (FAILED(com)) return 2;
    ComPtr<ITfThreadMgr> manager;
    if (FAILED(CoCreateInstance(CLSID_TF_ThreadMgr, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&manager)))) return 3;
    TfClientId client{};
    if (FAILED(manager->Activate(&client)) || !LoadLibraryW(L"Msftedit.dll")) return 4;
    ComPtr<IClassFactory> factory;
    ComPtr<ITfTextInputProcessor> service;
    ComPtr<ITfInputProcessorProfileMgr> profiles;
    if (useProfile) {
        const auto setup = InputProfiles(profiles);
        if (FAILED(setup)) return 5;
        ComPtr<ITfTextInputProcessor> comProbe;
        frame->comActivation = CoCreateInstance(DictateSpeechClass, nullptr, CLSCTX_INPROC_SERVER,
            IID_PPV_ARGS(&comProbe));
        if (FAILED(frame->comActivation)) return 6;
    } else {
        const auto module = LoadLibraryW((directory / L"dictate-tsf-proof.dll").c_str());
        if (!module) return 5;
        const auto factoryMethod = std::bit_cast<decltype(&DllGetClassObject)>(GetProcAddress(module, "DllGetClassObject"));
        if (!factoryMethod || FAILED(factoryMethod(DictateSpeechClass, IID_PPV_ARGS(&factory)))) return 7;
        if (FAILED(factory->CreateInstance(nullptr, IID_PPV_ARGS(&service))) || FAILED(service->Activate(manager.Get(), client))) return 8;
    }

    const auto host = CreateWindowExW(0, L"STATIC", L"Isolated Dictate composition test", WS_OVERLAPPEDWINDOW,
        10, 10, 590, 240, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    const auto first = CreateWindowExW(WS_EX_CLIENTEDGE, MSFTEDIT_CLASS, L"Before | After",
        WS_CHILD | WS_VISIBLE | ES_MULTILINE | WS_TABSTOP, 10, 10, 520, 70, host, nullptr, GetModuleHandleW(nullptr), nullptr);
    const auto second = CreateWindowExW(WS_EX_CLIENTEDGE, MSFTEDIT_CLASS, L"Second field",
        WS_CHILD | WS_VISIBLE | ES_MULTILINE | WS_TABSTOP, 10, 90, 520, 70, host, nullptr, GetModuleHandleW(nullptr), nullptr);
    if (!host || !first || !second) return 9;
    for (auto editor : {first, second}) SendMessageW(editor, EM_SETEDITSTYLE, SES_USECTF, SES_USECTF);
    ShowWindow(host, SW_SHOWNORMAL);
    SetActiveWindow(host);
    SetFocus(first);
    SendMessageW(first, EM_SETSEL, 8, 8);
    Pump();
    if (GetFocus() != first) return 10;
    if (useProfile) {
        frame->hostLanguage = InputLanguage();
        ComPtr<ITfInputProcessorProfiles> legacy;
        if (SUCCEEDED(profiles.As(&legacy))) {
            legacy->GetCurrentLanguage(&frame->hostLanguage);
            legacy->EnableLanguageProfile(DictateSpeechClass, frame->hostLanguage, DictateSpeechProfile, TRUE);
        }
        TF_INPUTPROCESSORPROFILE found{};
        frame->profileInfo = profiles->GetProfile(TF_PROFILETYPE_INPUTPROCESSOR, frame->hostLanguage,
            DictateSpeechClass, DictateSpeechProfile, nullptr, &found);
        frame->profileFlags = found.dwFlags;
        frame->profileActivation = profiles->ActivateProfile(TF_PROFILETYPE_INPUTPROCESSOR, frame->hostLanguage,
            DictateSpeechClass, DictateSpeechProfile, nullptr, TF_IPPMF_FORPROCESS | TF_IPPMF_ENABLEPROFILE);
        frame->legacyActivation = E_NOTIMPL;
        if (frame->profileActivation != S_OK && legacy) {
            frame->legacyActivation = legacy->ActivateLanguageProfile(DictateSpeechClass, frame->hostLanguage,
                DictateSpeechProfile);
        }
        frame->sessionActivation = E_NOTIMPL;
        if (frame->profileActivation != S_OK && frame->legacyActivation != S_OK) {
            frame->sessionActivation = profiles->ActivateProfile(TF_PROFILETYPE_INPUTPROCESSOR, frame->hostLanguage,
                DictateSpeechClass, DictateSpeechProfile, nullptr, TF_IPPMF_FORSESSION | TF_IPPMF_ENABLEPROFILE);
            if (frame->sessionActivation != S_OK) return 11;
        }
        Pump();
    }

    frame->targetWindow = reinterpret_cast<UINT_PTR>(host);
    frame->targetThread = GetCurrentThreadId();
    frame->targetProcess = GetCurrentProcessId();
    InterlockedExchange(&frame->hostReady, 1);
    LONG previous{};
    const auto deadline = GetTickCount64() + 20'000;
    while (GetTickCount64() < deadline) {
        Pump();
        const auto message = Read(&frame->hostRequest);
        if (message > previous) {
            previous = message;
            if (frame->hostAction == 3) break;
            if (frame->hostAction == 2) SetFocus(second);
            GetWindowTextW(first, frame->firstField, static_cast<int>(std::size(frame->firstField)));
            GetWindowTextW(second, frame->secondField, static_cast<int>(std::size(frame->secondField)));
            InterlockedExchange(&frame->hostReply, message);
        }
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 5, QS_ALLINPUT);
    }
    if (service) service->Deactivate();
    if (profiles) profiles->DeactivateProfile(TF_PROFILETYPE_INPUTPROCESSOR, InputLanguage(),
        DictateSpeechClass, DictateSpeechProfile, nullptr, TF_IPPMF_FORPROCESS);
    DestroyWindow(host);
    service.Reset();
    factory.Reset();
    manager->Deactivate();
    manager.Reset();
    CoUninitialize();
    UnmapViewOfFile(frame);
    CloseHandle(mapping);
    return 0;
}

HRESULT Request(BridgeFrame& frame, Command op, std::wstring_view text = {}) {
    frame.command = op;
    frame.characters = static_cast<DWORD>(text.size());
    if (!text.empty()) std::copy(text.begin(), text.end(), frame.transcript);
    const auto next = InterlockedIncrement(&frame.request);
    return Await(&frame.reply, next) ? frame.result : HRESULT_FROM_WIN32(WAIT_TIMEOUT);
}

bool Snapshot(BridgeFrame& frame, DWORD action, std::wstring_view first) {
    frame.hostAction = action;
    const auto next = InterlockedIncrement(&frame.hostRequest);
    return Await(&frame.hostReply, next) && frame.firstField == first && frame.secondField == std::wstring_view(L"Second field");
}

bool Check(HRESULT result, const char* label, HRESULT expected = S_OK) {
    const bool pass = result == expected;
    std::printf("%s: %s (0x%08lx)\n", label, pass ? "pass" : "failed", result);
    return pass;
}

bool Relay(BridgeFrame& frame) {
    if (Request(frame, Command::begin) != S_OK) return false;
    std::puts("ready");
    std::fflush(stdout);
    for (std::string line; std::getline(std::cin, line);) {
        const bool commit = line.starts_with("commit\t");
        if ((!commit && !line.starts_with("update\t")) || line.size() > 16000) return false;
        const auto bytes = std::string_view(line).substr(7);
        const auto size = static_cast<int>(bytes.size());
        const auto count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes.data(), size, nullptr, 0);
        if (count <= 0 || static_cast<unsigned>(count) > std::size(frame.transcript)) return false;
        std::wstring text(static_cast<size_t>(count), L'\0');
        if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes.data(), size, text.data(), count) != count) return false;
        if (Request(frame, commit ? Command::commit : Command::revise, text) != S_OK) return false;
        if (!Snapshot(frame, 1, L"Before |" + text + L" After")) return false;
        std::puts(commit ? "committed" : "updated");
        std::fflush(stdout);
        if (commit) return true;
    }
    return false;
}
}

int wmain(int argc, wchar_t** argv) {
    wchar_t executable[32768]{};
    if (!GetModuleFileNameW(nullptr, executable, static_cast<DWORD>(std::size(executable)))) return 1;
    const auto directory = std::filesystem::path(executable).parent_path();
    const auto mode = argc == 2 ? std::wstring_view(argv[1]) : std::wstring_view();
    if (mode == L"--registered-host" && !HostedRunner()) return 12;
    if (mode == L"--host" || mode == L"--registered-host") return Host(directory, mode == L"--registered-host");
    if (mode == L"--register" || mode == L"--unregister") {
        if (!HostedRunner()) return 12;
        if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED))) return 13;
        const auto result = RegisterProfile(directory, mode == L"--unregister");
        CoUninitialize();
        return Check(result, mode == L"--register" ? "register CI speech profile" : "remove CI speech profile") ? 0 : 14;
    }
    const bool registered = mode == L"--registered";
    if (registered && !HostedRunner()) return 12;
    const auto id = std::to_wstring(GetCurrentProcessId()) + L"-" + std::to_wstring(GetTickCount64());
    const auto channel = L"Local\\DictateTsfProof-" + id;
    const auto desktopName = L"DictateTsfProof-" + id;
    const auto desktop = registered ? nullptr : CreateDesktopW(desktopName.c_str(), nullptr, nullptr, 0, GENERIC_ALL, nullptr);
    if (!registered && !desktop) return 2;
    const auto mapping = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, sizeof(BridgeFrame), channel.c_str());
    auto* frame = Map(mapping);
    if (!frame) return 3;

    SetEnvironmentVariableW(L"DICTATE_TSF_PROOF_CHANNEL", channel.c_str());
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    startup.lpDesktop = registered ? nullptr : const_cast<wchar_t*>(desktopName.c_str());
    PROCESS_INFORMATION child{};
    std::wstring commandLine = L"\"" + std::wstring(executable) + (registered ? L"\" --registered-host" : L"\" --host");
    if (!CreateProcessW(executable, commandLine.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW,
        nullptr, nullptr, &startup, &child)) return 4;
    const auto ready = Await(&frame->hostReady, 1) && frame->targetProcess == child.dwProcessId;
    bool passed = ready;
    if (ready && mode == L"--relay") {
        passed = Relay(*frame);
    } else if (ready) {
        passed = Check(Request(*frame, Command::begin), "start composition in editor process")
            && Check(Request(*frame, Command::revise, L"Let us meet again."), "first whole-word result")
            && Snapshot(*frame, 1, L"Before |Let us meet again. After")
            && Check(Request(*frame, Command::revise, L"Let us meet at four for the review."), "replace prior result in one edit")
            && Snapshot(*frame, 2, L"Before |Let us meet at four for the review. After")
            && Check(Request(*frame, Command::revise, L"Later result"), "refuse edit after focus moved", E_ABORT)
            && Snapshot(*frame, 1, L"Before |Let us meet at four for the review. After");
    }
    frame->hostAction = 3;
    InterlockedIncrement(&frame->hostRequest);
    if (WaitForSingleObject(child.hProcess, 5000) != WAIT_OBJECT_0) {
        TerminateProcess(child.hProcess, 1);
        passed = false;
    }
    DWORD exitCode{};
    GetExitCodeProcess(child.hProcess, &exitCode);
    std::printf("Isolated editor: %s (host exit %lu, last HRESULT 0x%08lx)\n",
        passed ? "exact snapshots" : "test failed", exitCode, frame->result);
    if (registered) {
        std::printf("COM: 0x%08lx, profile lookup: 0x%08lx, flags: 0x%08lx, process: 0x%08lx, legacy: 0x%08lx, session: 0x%08lx, language: 0x%04x\n",
            frame->comActivation, frame->profileInfo, frame->profileFlags, frame->profileActivation,
            frame->legacyActivation, frame->sessionActivation, frame->hostLanguage);
    }
    CloseHandle(child.hThread);
    CloseHandle(child.hProcess);
    UnmapViewOfFile(frame);
    CloseHandle(mapping);
    if (desktop) CloseDesktop(desktop);
    return passed && exitCode == 0 ? 0 : 1;
}
