#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <msctf.h>
#include <shlobj.h>
#include <wrl/client.h>

#include <filesystem>
#include <set>
#include <string>

#include "profile.hpp"

using Microsoft::WRL::ComPtr;
namespace {
constexpr const GUID* Categories[] = {
    &GUID_TFCAT_TIP_SPEECH, &GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT, &GUID_TFCAT_TIPCAP_UIELEMENTENABLED,
};

class Apartment {
public:
    Apartment() : initialized(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED)) {}
    ~Apartment() { if (SUCCEEDED(initialized)) CoUninitialize(); }
    HRESULT initialized;
};

LANGID InputLanguage(DWORD thread = 0) {
    return LOWORD(reinterpret_cast<UINT_PTR>(GetKeyboardLayout(thread)));
}

std::wstring RegistryKey() {
    wchar_t clsid[40]{};
    StringFromGUID2(TextServiceId, clsid, static_cast<int>(std::size(clsid)));
    return L"Software\\Classes\\CLSID\\" + std::wstring(clsid);
}

std::wstring KnownInstallPath() {
    PWSTR folder{};
    if (FAILED(SHGetKnownFolderPath(FOLDERID_ProgramFilesX64, KF_FLAG_DEFAULT, nullptr, &folder))) return {};
    const auto path = (std::filesystem::path(folder) / L"Dictate" / L"engine" / L"text-service" / L"dictate-tsf.dll").wstring();
    CoTaskMemFree(folder);
    return path;
}

std::wstring ModulePath() {
    HMODULE module{};
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
        reinterpret_cast<LPCWSTR>(&Categories), &module)) return {};
    std::wstring path(32768, L'\0');
    const auto size = GetModuleFileNameW(module, path.data(), static_cast<DWORD>(path.size()));
    if (!size || size == path.size()) return {};
    path.resize(size);
    return path;
}

bool RegisteredAt(const std::wstring& path) {
    const auto key = RegistryKey() + L"\\InprocServer32";
    std::wstring stored(32768, L'\0');
    DWORD size = static_cast<DWORD>(stored.size() * sizeof(wchar_t));
    return RegGetValueW(HKEY_LOCAL_MACHINE, key.c_str(), nullptr, RRF_RT_REG_SZ, nullptr, stored.data(), &size)
        == ERROR_SUCCESS && _wcsicmp(stored.c_str(), path.c_str()) == 0;
}

HRESULT StoreServer(const std::wstring& path) {
    HKEY server{};
    const auto key = RegistryKey() + L"\\InprocServer32";
    auto result = RegCreateKeyExW(HKEY_LOCAL_MACHINE, key.c_str(), 0, nullptr, 0, KEY_SET_VALUE, nullptr, &server, nullptr);
    if (result != ERROR_SUCCESS) return HRESULT_FROM_WIN32(result);
    result = RegSetValueExW(server, nullptr, 0, REG_SZ, reinterpret_cast<const BYTE*>(path.c_str()),
        static_cast<DWORD>((path.size() + 1) * sizeof(wchar_t)));
    if (result == ERROR_SUCCESS) {
        constexpr wchar_t threading[] = L"Apartment";
        result = RegSetValueExW(server, L"ThreadingModel", 0, REG_SZ, reinterpret_cast<const BYTE*>(threading), sizeof(threading));
    }
    RegCloseKey(server);
    return HRESULT_FROM_WIN32(result);
}

HRESULT RegisterSpeech(ITfInputProcessorProfiles* profiles, ITfCategoryMgr* categories, const std::wstring& path) {
    const auto registered = profiles->Register(TextServiceId);
    if (FAILED(registered)) return registered;
    for (const auto category : Categories) {
        const auto result = categories->RegisterCategory(TextServiceId, *category, TextServiceId);
        if (FAILED(result)) return result;
    }
    const std::set<LANGID> languages{GetUserDefaultLangID(), GetSystemDefaultLangID(), InputLanguage()};
    constexpr wchar_t name[] = L"Dictate";
    for (const auto language : languages) {
        if (!language) continue;
        const auto result = profiles->AddLanguageProfile(TextServiceId, language, SpeechProfileId,
            name, static_cast<ULONG>(std::size(name) - 1), path.c_str(), static_cast<ULONG>(path.size()), 0);
        if (FAILED(result)) return result;
    }
    return S_OK;
}

void RemoveSpeech(ITfInputProcessorProfiles* profiles, ITfCategoryMgr* categories) {
    for (const auto category : Categories) categories->UnregisterCategory(TextServiceId, *category, TextServiceId);
    profiles->Unregister(TextServiceId);
}

HRESULT ChangeRegistration(bool install) {
    const auto path = ModulePath();
    const auto expected = KnownInstallPath();
    if (path.empty() || expected.empty() || _wcsicmp(path.c_str(), expected.c_str()) != 0) return E_ACCESSDENIED;
    if (!install && !RegisteredAt(path)) return S_OK;

    // Never make a DLL behind a junction or symlink available to other processes.
    if (install) {
        const auto file = CreateFileW(path.c_str(), FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_DELETE,
            nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (file == INVALID_HANDLE_VALUE) return HRESULT_FROM_WIN32(GetLastError());
        std::wstring resolved(32768, L'\0');
        const auto length = GetFinalPathNameByHandleW(file, resolved.data(), static_cast<DWORD>(resolved.size()), FILE_NAME_NORMALIZED);
        CloseHandle(file);
        if (!length || length >= resolved.size() || _wcsicmp(resolved.c_str(), (L"\\\\?\\" + expected).c_str()) != 0) return E_ACCESSDENIED;
    }

    const Apartment apartment;
    if (FAILED(apartment.initialized)) return apartment.initialized;
    ComPtr<ITfInputProcessorProfiles> profiles;
    auto result = CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&profiles));
    if (FAILED(result)) return result;
    ComPtr<ITfCategoryMgr> categories;
    result = CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&categories));
    if (FAILED(result)) return result;
    if (install) {
        result = StoreServer(path);
        if (FAILED(result)) return result;
        result = RegisterSpeech(profiles.Get(), categories.Get(), path);
        if (SUCCEEDED(result)) return result;
    }
    RemoveSpeech(profiles.Get(), categories.Get());
    const auto removed = RegDeleteTreeW(HKEY_LOCAL_MACHINE, RegistryKey().c_str());
    if (install) return result;
    return removed == ERROR_FILE_NOT_FOUND ? S_OK : HRESULT_FROM_WIN32(removed);
}
}

STDAPI DllRegisterServer() { return ChangeRegistration(true); }
STDAPI DllUnregisterServer() { return ChangeRegistration(false); }

STDAPI DictateActivateProfile() {
    const auto path = ModulePath();
    if (path.empty() || !RegisteredAt(path)) return E_FAIL;
    const Apartment apartment;
    if (FAILED(apartment.initialized) && apartment.initialized != RPC_E_CHANGED_MODE) return apartment.initialized;
    ComPtr<ITfInputProcessorProfileMgr> profiles;
    const auto created = CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&profiles));
    if (FAILED(created)) return created;
    const auto thread = GetWindowThreadProcessId(GetForegroundWindow(), nullptr);
    return profiles->ActivateProfile(TF_PROFILETYPE_INPUTPROCESSOR, InputLanguage(thread), TextServiceId,
        SpeechProfileId, nullptr, TF_IPPMF_FORSESSION | TF_IPPMF_ENABLEPROFILE);
}
