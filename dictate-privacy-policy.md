---
layout: default
title: Dictate privacy policy
permalink: /privacy/
---

# Dictate privacy policy

Updated 11 December 2026.

This policy covers current versions of Dictate, a voice typing app from Arc
Forge Labs. Your computer turns your speech into text. Arc Forge does not
receive your audio or text. Dictate works without an account, subscription,
or internet connection.

## What Dictate uses and keeps

- **Microphone.** Dictate uses your microphone while you dictate or record a
  note. It does not save the audio as a recording.
- **Text and settings.** Dictate stores history, notes, custom words and
  settings under your account on your computer. On Linux, look in
  `~/.config/dictate/` and `~/.local/share/dictate/`. On Windows, look in
  `%APPDATA%\dictate\` and `%LOCALAPPDATA%\dictate\`.
- **The app you type into.** Dictate sends the text to the app you chose on your
  computer. That app can store or share the text according to its own rules.
  On some systems, Dictate uses the clipboard to paste the text. It can read
  the clipboard to save and restore what was there. It does not keep or send
  a copy of that clipboard data.
- **Logs.** Dictate keeps logs on your computer to help fix problems. They can
  include file paths and error messages. Dictate logs the length of a finished
  dictation, so the log contains no words from that dictation. Dictate does not
  send logs to Arc Forge.

You can clear history in Dictate. Use `dictate export-local` to save your history
and notes to a file. You can delete the local folders by hand or use the
uninstaller's remove-user-data option where available. Removing the Linux
package on its own leaves those folders in place.

## When Dictate uses the internet

Dictate does not use the internet to transcribe. The desktop package includes
its speech model. An update check may contact GitHub or npm, and a download may
come from GitHub or jsDelivr. If you install from source or select an extra
model, Dictate may get that model from Hugging Face. Those services can receive
standard web request information, such as your IP address. The requests contain
no audio or dictation text.

The Microsoft Store handles its own installs, updates and usage reports.
Dictate sends no analytics, usage reports or crash reports. It turns off the
built-in reports from ONNX Runtime and Hugging Face Hub.

GitHub hosts this page. If you contact Arc Forge, we use the details you share
to answer your request. Public GitHub issues are visible to anyone. Check logs
and remove personal details before sharing them.

## Older versions

Older versions offered accounts and cloud features. Those features were
removed in September 2026. Dictate 2026.9.27 and earlier also sent model
usage or timing reports through its speech libraries. ONNX Runtime reports
included a device ID. The reports contained no audio or transcript text.

## Contact

Email [hello@arcforge.au](mailto:hello@arcforge.au) for a privacy question or
request. See the [Dictate terms](https://arcforgelabs.github.io/dictate/terms/) and
[third-party notices](https://github.com/arcforgelabs/dictate/blob/master/THIRD_PARTY_NOTICES.md).
