#include "composition.hpp"
#include "profile.hpp"

#include <cstddef>
#include <cstdint>
#include <memory>
#include <vector>

namespace {
constexpr wchar_t Dispatcher[] = L"ArcForgeDictateLiveText";
constexpr wchar_t PipePrefix[] = L"\\\\.\\pipe\\ArcForge.Dictate.LiveText.";

enum class Command : std::uint32_t { Begin = 1, Revise, Commit };

struct Message {
    std::uint64_t window;
    Command command;
    std::uint32_t units;
    wchar_t text[4096];
};
static_assert(offsetof(Message, text) == 16);

class Handle {
public:
    explicit Handle(HANDLE value = nullptr) : handle_(value) {}
    ~Handle() { Reset(); }
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    explicit operator bool() const { return handle_ && handle_ != INVALID_HANDLE_VALUE; }
    HANDLE Get() const { return handle_; }
    void Reset(HANDLE value = nullptr) {
        if (*this) CloseHandle(handle_);
        handle_ = value;
    }
private:
    HANDLE handle_;
};

std::vector<BYTE> ReadToken(HANDLE token, TOKEN_INFORMATION_CLASS information) {
    DWORD size{};
    GetTokenInformation(token, information, nullptr, 0, &size);
    std::vector<BYTE> data(size);
    if (size && GetTokenInformation(token, information, data.data(), size, &size)) return data;
    return {};
}

DWORD Integrity(HANDLE token) {
    const auto data = ReadToken(token, TokenIntegrityLevel);
    if (data.empty()) return 0;
    const auto sid = reinterpret_cast<const TOKEN_MANDATORY_LABEL*>(data.data())->Label.Sid;
    return *GetSidSubAuthority(sid, *GetSidSubAuthorityCount(sid) - 1);
}

bool Medium(DWORD level) {
    return level >= SECURITY_MANDATORY_MEDIUM_RID && level < SECURITY_MANDATORY_HIGH_RID;
}

bool DesktopToken() {
    HANDLE token{};
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return false;
    const Handle handle(token);
    return Medium(Integrity(token));
}

bool VerifyServer(HANDLE pipe) {
    ULONG pid{};
    if (!GetNamedPipeServerProcessId(pipe, &pid) || pid == GetCurrentProcessId()) return false;
    const Handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    if (!process) return false;
    HANDLE localRaw{}, remoteRaw{};
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &localRaw)) return false;
    const Handle local(localRaw);
    if (!OpenProcessToken(process.Get(), TOKEN_QUERY, &remoteRaw)) return false;
    const Handle remote(remoteRaw);
    const auto localLevel = Integrity(local.Get());
    if (!Medium(localLevel) || Integrity(remote.Get()) != localLevel) return false;
    const auto own = ReadToken(local.Get(), TokenUser);
    const auto sender = ReadToken(remote.Get(), TokenUser);
    return !own.empty() && !sender.empty() && EqualSid(reinterpret_cast<const TOKEN_USER*>(own.data())->User.Sid,
        reinterpret_cast<const TOKEN_USER*>(sender.data())->User.Sid);
}

class Service final : public RuntimeClass<RuntimeClassFlags<ClassicCom>,
    Microsoft::WRL::ChainInterfaces<ITfTextInputProcessorEx, ITfTextInputProcessor>, ITfThreadMgrEventSink> {
public:
    HRESULT STDMETHODCALLTYPE ActivateEx(ITfThreadMgr* manager, TfClientId client, DWORD flags) override {
        return (flags & TF_TMAE_SECUREMODE) ? S_OK : Activate(manager, client);
    }

    HRESULT STDMETHODCALLTYPE Activate(ITfThreadMgr* manager, TfClientId client) override {
        if (!DesktopToken()) return S_OK;
        manager_ = manager;
        client_ = client;
        auto result = manager_.As(&source_);
        if (FAILED(result)) return RejectActivation(result);
        result = source_->AdviseSink(IID_ITfThreadMgrEventSink, static_cast<ITfThreadMgrEventSink*>(this), &sink_);
        if (FAILED(result)) return RejectActivation(result);
        HMODULE module{};
        if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
            reinterpret_cast<LPCWSTR>(&Dispatcher), &module)) return RejectActivation(HRESULT_FROM_WIN32(GetLastError()));
        WNDCLASSW style{};
        style.lpfnWndProc = Dispatch;
        style.hInstance = module;
        style.lpszClassName = Dispatcher;
        if (!RegisterClassW(&style) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
            return RejectActivation(HRESULT_FROM_WIN32(GetLastError()));
        }
        window_ = CreateWindowExW(0, Dispatcher, nullptr, 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr, module, this);
        if (!window_ || !SetTimer(window_, 1, 20, nullptr)) return RejectActivation(HRESULT_FROM_WIN32(GetLastError()));
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE Deactivate() override {
        Disconnect();
        if (window_) {
            DestroyWindow(window_);
            window_ = nullptr;
        }
        if (source_ && sink_ != TF_INVALID_COOKIE) source_->UnadviseSink(sink_);
        sink_ = TF_INVALID_COOKIE;
        source_.Reset();
        manager_.Reset();
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE OnInitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnUninitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnPushContext(ITfContext*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnPopContext(ITfContext*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnSetFocus(ITfDocumentMgr* current, ITfDocumentMgr* previous) override {
        if (draft_ && current != previous) lost_ = true;
        return S_OK;
    }

private:
    static LRESULT CALLBACK Dispatch(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
        if (message == WM_NCCREATE) {
            const auto creation = reinterpret_cast<CREATESTRUCTW*>(lparam);
            SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(creation->lpCreateParams));
        }
        if (message == WM_TIMER) {
            const auto service = reinterpret_cast<Service*>(GetWindowLongPtrW(window, GWLP_USERDATA));
            if (service) service->Receive();
            return 0;
        }
        return DefWindowProcW(window, message, wparam, lparam);
    }

    HRESULT RejectActivation(HRESULT result) {
        Deactivate();
        return result;
    }

    void Disconnect() {
        if (draft_) {
            draft_->Finish();
            draft_.reset();
        }
        pipe_.Reset();
    }

    bool Connect() {
        ComPtr<ITfDocumentMgr> document;
        ComPtr<ITfContext> context;
        if (FAILED(manager_->GetFocus(&document)) || !document || FAILED(document->GetTop(&context)) || !context) return false;
        const auto name = std::wstring(PipePrefix) + std::to_wstring(GetCurrentProcessId());
        pipe_.Reset(CreateFileW(name.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_EXISTING,
            SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr));
        if (!pipe_) return false;
        DWORD mode = PIPE_READMODE_MESSAGE | PIPE_NOWAIT;
        if (!VerifyServer(pipe_.Get()) || !SetNamedPipeHandleState(pipe_.Get(), &mode, nullptr, nullptr)) {
            pipe_.Reset();
            return false;
        }
        lost_ = false;
        return true;
    }

    HRESULT Edit(const Message& message, DWORD bytes, HWND root, HWND editor) {
        if (lost_ || message.window != reinterpret_cast<std::uintptr_t>(root)
            || message.units == 0 || message.units > std::size(message.text)
            || bytes != offsetof(Message, text) + message.units * sizeof(wchar_t)) return E_ABORT;
        const std::wstring_view text(message.text, message.units);
        if (message.command == Command::Begin) {
            if (draft_) return E_ABORT;
            draft_ = std::make_unique<Draft>(manager_.Get(), client_, editor);
            return draft_->Begin(text);
        }
        if (!draft_ || (message.command != Command::Revise && message.command != Command::Commit)) return E_ABORT;
        const auto result = draft_->Update(text);
        if (FAILED(result) || message.command != Command::Commit) return result;
        const auto ended = draft_->Finish();
        draft_.reset();
        return ended;
    }

    void Receive() {
        const auto editor = GetFocus();
        const auto root = GetForegroundWindow();
        if (!editor || !root || GetAncestor(editor, GA_ROOT) != root || lost_) {
            if (pipe_) Disconnect();
            if (!editor || !root || GetAncestor(editor, GA_ROOT) != root) return;
        }
        if (!pipe_ && !Connect()) return;
        Message message{};
        DWORD received{};
        if (!ReadFile(pipe_.Get(), &message, sizeof(message), &received, nullptr)) {
            if (GetLastError() != ERROR_NO_DATA) Disconnect();
            return;
        }
        const auto result = Edit(message, received, root, editor);
        DWORD sent{};
        if (!WriteFile(pipe_.Get(), &result, sizeof(result), &sent, nullptr) || sent != sizeof(result) || FAILED(result)) {
            Disconnect();
        }
    }

    ComPtr<ITfThreadMgr> manager_;
    ComPtr<ITfSource> source_;
    TfClientId client_{};
    DWORD sink_ = TF_INVALID_COOKIE;
    HWND window_{};
    Handle pipe_;
    bool lost_{};
    std::unique_ptr<Draft> draft_;
};

class Factory final : public RuntimeClass<RuntimeClassFlags<ClassicCom>, IClassFactory> {
public:
    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown* outer, REFIID iid, void** created) override {
        if (outer) return CLASS_E_NOAGGREGATION;
        const auto service = Make<Service>();
        return service ? service->QueryInterface(iid, created) : E_OUTOFMEMORY;
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL) override { return S_OK; }
};
}

STDAPI DllGetClassObject(REFCLSID id, REFIID iid, void** output) {
    if (!output) return E_POINTER;
    *output = nullptr;
    if (id != TextServiceId) return CLASS_E_CLASSNOTAVAILABLE;
    const auto factory = Make<Factory>();
    return factory ? factory->QueryInterface(iid, output) : E_OUTOFMEMORY;
}

STDAPI DllCanUnloadNow() { return S_FALSE; }
