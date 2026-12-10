#include "composition.hpp"
#include "bridge_protocol.hpp"

#include <iterator>
#include <memory>

namespace {
constexpr wchar_t ChannelPrefix[] = L"Local\\DictateTsfProof-";
constexpr wchar_t DispatcherClass[] = L"DictateTsfProofDispatcher";

class TextService final : public RuntimeClass<RuntimeClassFlags<ClassicCom>,
    ITfTextInputProcessor, ITfThreadMgrEventSink> {
public:
    HRESULT STDMETHODCALLTYPE Activate(ITfThreadMgr* manager, TfClientId client) override {
        wchar_t channel[90]{};
        const auto length = GetEnvironmentVariableW(L"DICTATE_TSF_PROOF_CHANNEL", channel,
            static_cast<DWORD>(std::size(channel)));
        if (!length || length >= std::size(channel) || !std::wstring_view(channel).starts_with(ChannelPrefix)) {
            return S_OK;
        }
        mapping_ = OpenFileMappingW(FILE_MAP_READ | FILE_MAP_WRITE, FALSE, channel);
        if (!mapping_) return HRESULT_FROM_WIN32(GetLastError());
        frame_ = static_cast<BridgeFrame*>(MapViewOfFile(mapping_, FILE_MAP_READ | FILE_MAP_WRITE, 0, 0,
            sizeof(BridgeFrame)));
        if (!frame_) return FailActivation(HRESULT_FROM_WIN32(GetLastError()));

        manager_ = manager;
        client_ = client;
        auto result = manager_.As(&source_);
        if (FAILED(result)) return FailActivation(result);
        result = source_->AdviseSink(IID_ITfThreadMgrEventSink, static_cast<ITfThreadMgrEventSink*>(this), &sink_);
        if (FAILED(result)) return FailActivation(result);

        HMODULE module{};
        if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
            reinterpret_cast<LPCWSTR>(&DispatcherClass), &module)) {
            return FailActivation(HRESULT_FROM_WIN32(GetLastError()));
        }
        WNDCLASSW type{};
        type.lpfnWndProc = Dispatch;
        type.hInstance = module;
        type.lpszClassName = DispatcherClass;
        if (!RegisterClassW(&type) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
            return FailActivation(HRESULT_FROM_WIN32(GetLastError()));
        }
        dispatcher_ = CreateWindowExW(0, DispatcherClass, nullptr, 0, 0, 0, 0, 0, HWND_MESSAGE,
            nullptr, module, this);
        if (!dispatcher_ || !SetTimer(dispatcher_, 1, 15, nullptr)) {
            return FailActivation(HRESULT_FROM_WIN32(GetLastError()));
        }
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE Deactivate() override {
        ReleaseDraft();
        if (dispatcher_) {
            DestroyWindow(dispatcher_);
            dispatcher_ = nullptr;
        }
        if (source_ && sink_ != TF_INVALID_COOKIE) {
            source_->UnadviseSink(sink_);
            sink_ = TF_INVALID_COOKIE;
        }
        source_.Reset();
        manager_.Reset();
        if (frame_) {
            UnmapViewOfFile(frame_);
            frame_ = nullptr;
        }
        if (mapping_) {
            CloseHandle(mapping_);
            mapping_ = nullptr;
        }
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE OnInitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnUninitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnPushContext(ITfContext*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnPopContext(ITfContext*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnSetFocus(ITfDocumentMgr* current, ITfDocumentMgr* previous) override {
        if (current != previous && draft_) lost_ = true;
        return S_OK;
    }

private:
    static LRESULT CALLBACK Dispatch(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
        if (message == WM_NCCREATE) {
            const auto creation = reinterpret_cast<CREATESTRUCTW*>(lparam);
            SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(creation->lpCreateParams));
        }
        if (message == WM_TIMER) {
            const auto service = reinterpret_cast<TextService*>(GetWindowLongPtrW(window, GWLP_USERDATA));
            if (service) service->Receive();
            return 0;
        }
        return DefWindowProcW(window, message, wparam, lparam);
    }

    HRESULT FailActivation(HRESULT result) {
        Deactivate();
        return result;
    }

    void ReleaseDraft() {
        if (draft_) {
            draft_->Finish();
            draft_.reset();
        }
    }

    HRESULT Apply(HWND root) {
        if (frame_->command == Command::detach) {
            ReleaseDraft();
            lost_ = true;
            return S_OK;
        }
        const auto editor = GetFocus();
        // The proof runs on an isolated desktop that is never switched to.
        // GetActiveWindow is local to that fixture's GUI thread.
        if (!editor || GetAncestor(editor, GA_ROOT) != root || GetActiveWindow() != root) {
            ReleaseDraft();
            lost_ = true;
            return E_ABORT;
        }
        if (frame_->command == Command::begin) {
            if (draft_) return E_UNEXPECTED;
            lost_ = false;
            draft_ = std::make_unique<Draft>(manager_.Get(), client_, editor);
            const auto result = draft_->Begin();
            if (FAILED(result)) draft_.reset();
            return result;
        }
        if (!draft_ || lost_ || frame_->characters == 0 || frame_->characters > std::size(frame_->transcript)) {
            ReleaseDraft();
            return E_ABORT;
        }
        if (frame_->command != Command::revise && frame_->command != Command::commit) return E_INVALIDARG;
        auto result = draft_->Update({frame_->transcript, frame_->characters});
        if (FAILED(result)) {
            ReleaseDraft();
            lost_ = true;
        } else if (frame_->command == Command::commit) {
            result = draft_->Finish();
            if (SUCCEEDED(result)) draft_.reset();
        }
        return result;
    }

    void Receive() {
        const auto request = InterlockedCompareExchange(&frame_->request, 0, 0);
        if (request <= last_ || frame_->targetThread != GetCurrentThreadId()
            || frame_->targetProcess != GetCurrentProcessId()) return;
        last_ = request;
        const auto root = reinterpret_cast<HWND>(frame_->targetWindow);
        frame_->result = GetWindowThreadProcessId(root, nullptr) == GetCurrentThreadId() ? Apply(root) : E_ABORT;
        InterlockedExchange(&frame_->reply, request);
    }

    ComPtr<ITfThreadMgr> manager_;
    ComPtr<ITfSource> source_;
    TfClientId client_{};
    DWORD sink_ = TF_INVALID_COOKIE;
    HWND dispatcher_{};
    HANDLE mapping_{};
    BridgeFrame* frame_{};
    LONG last_{};
    bool lost_{};
    std::unique_ptr<Draft> draft_;
};

class Factory final : public RuntimeClass<RuntimeClassFlags<ClassicCom>, IClassFactory> {
public:
    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown* outer, REFIID interfaceId, void** created) override {
        if (!created) return E_POINTER;
        *created = nullptr;
        if (outer) return CLASS_E_NOAGGREGATION;
        const auto service = Make<TextService>();
        return service ? service->QueryInterface(interfaceId, created) : E_OUTOFMEMORY;
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL) override { return S_OK; }
};
}

STDAPI DllGetClassObject(REFCLSID clsid, REFIID iid, void** value) {
    if (!value) return E_POINTER;
    *value = nullptr;
    if (clsid != DictateSpeechClass) return CLASS_E_CLASSNOTAVAILABLE;
    const auto factory = Make<Factory>();
    return factory ? factory->QueryInterface(iid, value) : E_OUTOFMEMORY;
}

STDAPI DllCanUnloadNow() {
    return S_FALSE;  // The fixture keeps its text service loaded for the lifetime of the editor.
}
