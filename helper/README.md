# VoxScribe Calendar Helper

A small app that holds the calendar and reminders permission of the person signed in on the engine's Mac,
and answers the engine on a Unix socket. How it fits the engine, its limits and its failures:
[docs/tools/apple-calendar-and-reminders.md](../docs/tools/apple-calendar-and-reminders.md).

| Folder | Holds |
|---|---|
| `Core/` | the wire format, the request handler and the socket server. No EventKit |
| `App/` | EventKit, the window and `Info.plist` |
| `Tests/` | checks for `Core/`, and a server with made-up entries |

```bash
helper/build.sh test     # build and run the checks; it cannot reach a calendar
helper/build.sh          # build and sign build/VoxScribe Calendar Helper.app; it does not start it
helper/install.sh        # on the engine's Mac: build, copy to ~/Applications, start at sign-in
helper/uninstall.sh      # remove all of that
```

It needs macOS 14 and Apple's Command Line Tools. Nothing is downloaded.

## Permission and signature

macOS ties the permission to the app's signature. An ad hoc signature is a digest of the build, so every
rebuild is a new app to macOS and has to be allowed again. If the window then says "not allowed" without
having asked, forget the old answer and press the button again:

```bash
tccutil reset Calendar com.voxscribe.calendar-helper
tccutil reset Reminders com.voxscribe.calendar-helper
```

To keep the permission over rebuilds, sign with a certificate that stays the same. A self-signed code
signing certificate in the login keychain is enough on one's own Mac:

```bash
HELPER_SIGN_IDENTITY="name of the certificate" helper/install.sh
```

To give the app to anybody else it needs a Developer ID Application certificate, the hardened runtime
(`codesign --options runtime`) with the entitlements `com.apple.security.personal-information.calendars` and
`com.apple.security.personal-information.reminders`, and notarization by Apple. None of that is set up here.
