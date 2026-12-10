#pragma once
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <msctf.h>
#include <wrl/client.h>
#include <wrl/implements.h>
#include <cstdio>
#include <functional>
#include <string>
#include <string_view>
#include <utility>

using Microsoft::WRL::ComPtr;
using Microsoft::WRL::Make;
using Microsoft::WRL::RuntimeClass;
using Microsoft::WRL::RuntimeClassFlags;
using Microsoft::WRL::ClassicCom;

class EditSession final : public RuntimeClass<RuntimeClassFlags<ClassicCom>, ITfEditSession> {
public:
    explicit EditSession(std::function<HRESULT(TfEditCookie)> edit) : edit_(std::move(edit)) {}
    HRESULT STDMETHODCALLTYPE DoEditSession(TfEditCookie cookie) override { return edit_(cookie); }

private:
    std::function<HRESULT(TfEditCookie)> edit_;
};

class CompositionSink final : public RuntimeClass<RuntimeClassFlags<ClassicCom>, ITfCompositionSink> {
public:
    HRESULT STDMETHODCALLTYPE OnCompositionTerminated(TfEditCookie, ITfComposition*) override {
        terminated = true;
        return S_OK;
    }
    bool terminated = false;
};

HRESULT Selection(ITfContext* context, TfEditCookie cookie, ComPtr<ITfRange>& range) {
    TF_SELECTION selection{};
    ULONG fetched{};
    const auto result = context->GetSelection(cookie, TF_DEFAULT_SELECTION, 1, &selection, &fetched);
    if (FAILED(result)) return result;
    range.Attach(selection.range);
    return fetched == 1 && range ? S_OK : E_FAIL;
}

HRESULT RequestEdit(ITfContext* context, TfClientId client, std::function<HRESULT(TfEditCookie)> edit) {
    auto session = Make<EditSession>(std::move(edit));
    if (!session) return E_OUTOFMEMORY;
    HRESULT edited = E_UNEXPECTED;
    const auto requested = context->RequestEditSession(client, session.Get(), TF_ES_SYNC | TF_ES_READWRITE, &edited);
    return FAILED(requested) ? requested : edited;
}

class Draft {
public:
    Draft(ITfThreadMgr* manager, TfClientId client, HWND editor)
        : manager_(manager), client_(client), editor_(editor) {}

    HRESULT Begin() {
        if (composition_ || GetFocus() != editor_) return E_ABORT;
        auto result = FocusedContext(context_);
        if (FAILED(result)) return result;
        TF_STATUS status{};
        result = context_->GetStatus(&status);
        if (FAILED(result)) return result;
        if ((status.dwDynamicFlags & TF_SD_READONLY) != 0) return TF_E_READONLY;
        return Edit([this](TfEditCookie cookie) {
            ComPtr<ITfRange> insertion;
            auto result = Selection(context_.Get(), cookie, insertion);
            if (FAILED(result)) return result;
            BOOL empty{};
            result = insertion->IsEmpty(cookie, &empty);
            if (FAILED(result)) return result;
            if (!empty) return E_ABORT;
            ComPtr<ITfContextComposition> composer;
            result = context_.As(&composer);
            if (FAILED(result)) return result;
            sink_ = Make<CompositionSink>();
            if (!sink_) return E_OUTOFMEMORY;
            result = composer->StartComposition(cookie, insertion.Get(), sink_.Get(), &composition_);
            if (FAILED(result)) return result;
            previous_.clear();
            return composition_ ? S_OK : E_ABORT;
        });
    }

    HRESULT Update(std::wstring_view text) {
        ComPtr<ITfContext> focus;
        if (!Active() || GetFocus() != editor_ || FAILED(FocusedContext(focus)) || focus.Get() != context_.Get()) {
            std::fprintf(stderr, "Composition context unavailable; active=%d, editor focused=%d\n", Active(), GetFocus() == editor_);
            return E_ABORT;
        }
        if (text.size() > 4096) return E_INVALIDARG;
        return Edit([&, this](TfEditCookie cookie) {
            ComPtr<ITfRange> range;
            auto result = composition_->GetRange(&range);
            if (FAILED(result)) return result;
            result = OwnsRange(cookie, range.Get());
            if (FAILED(result)) return result;

            ComPtr<ITfRange> caret;
            result = Selection(context_.Get(), cookie, caret);
            if (FAILED(result)) return result;
            LONG start{}, end{};
            result = caret->CompareStart(cookie, range.Get(), TF_ANCHOR_END, &start);
            if (FAILED(result)) return result;
            result = caret->CompareEnd(cookie, range.Get(), TF_ANCHOR_END, &end);
            if (FAILED(result)) return result;
            if (start || end) {
                std::fprintf(stderr, "Selection departed from composition end: %ld:%ld\n", start, end);
                return E_ABORT;
            }

            result = range->SetText(cookie, 0, text.data(), static_cast<LONG>(text.size()));
            if (FAILED(result)) return result;
            previous_ = text;
            result = composition_->GetRange(&caret);
            if (FAILED(result)) return result;
            result = caret->Collapse(cookie, TF_ANCHOR_END);
            if (FAILED(result)) return result;
            TF_SELECTION selection{caret.Get(), {TF_AE_NONE, FALSE}};
            return context_->SetSelection(cookie, 1, &selection);
        });
    }

    HRESULT Finish(bool cancel = false) {
        if (!Active()) {
            composition_.Reset();
            return S_FALSE;
        }
        const auto result = Edit([&, this](TfEditCookie cookie) {
            if (cancel) {
                ComPtr<ITfRange> range;
                if (SUCCEEDED(composition_->GetRange(&range)) && SUCCEEDED(OwnsRange(cookie, range.Get()))) {
                    const auto clear = range->SetText(cookie, 0, L"", 0);
                    if (FAILED(clear)) return clear;
                }
            }
            return composition_->EndComposition(cookie);
        });
        if (SUCCEEDED(result)) composition_.Reset();
        return result;
    }

private:
    bool Active() const { return composition_ && sink_ && !sink_->terminated; }

    HRESULT FocusedContext(ComPtr<ITfContext>& context) const {
        ComPtr<ITfDocumentMgr> document;
        const auto result = manager_->GetFocus(&document);
        if (FAILED(result)) return result;
        return document ? document->GetTop(&context) : E_ABORT;
    }

    HRESULT Edit(std::function<HRESULT(TfEditCookie)> edit) const {
        return RequestEdit(context_.Get(), client_, std::move(edit));
    }

    HRESULT OwnsRange(TfEditCookie cookie, ITfRange* range) const {
        std::wstring current(previous_.size() + 1, L'\0');
        ULONG copied{};
        const auto result = range->GetText(cookie, 0, current.data(), static_cast<ULONG>(current.size()), &copied);
        if (FAILED(result)) return result;
        current.resize(copied);
        return current == previous_ ? S_OK : E_ABORT;
    }

    ITfThreadMgr* manager_;
    TfClientId client_;
    HWND editor_;
    ComPtr<ITfContext> context_;
    ComPtr<ITfComposition> composition_;
    ComPtr<CompositionSink> sink_;
    std::wstring previous_;
};

