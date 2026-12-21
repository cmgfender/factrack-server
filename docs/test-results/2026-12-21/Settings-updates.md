# Settings updates and browser checks

- The update card still displayed 0.4.0 changes. Dismissing that version also hid later announcements. Settings now shows versioned highlights and remembers the newest release acknowledged in this browser. Each server subpath has its own preference. Browser storage is optional.
- When the initial settings request failed, the page offered controls before it could save changes. The notice is independent of that request. Editing waits for the saved preferences. The user can retry a failed settings, media or usage request.
- Browser requests for the three conventional icon addresses returned 404. They now use the existing static images and cache validators. Tested directly and behind proxies that preserve or strip the prefix, including with sign-in enabled.
- At 320 pixels the navigation extended past the viewport. Reduced phone padding and allowed links to wrap. Rechecked the card and navigation at 320, 375, 390, 430, 768 and 1,084 pixels. The links stayed within the server subpath and dismissal survived a reload.
- The owner confirmed that Safari opens the Library much faster on 0.5.1. This is feedback on the previous release. The new checks cover the Settings card separately.

## For each release

Prepend a short entry in `factrack/web/updates.py` when changing the package version. Include links to the affected pages when useful. Keep the latest changes first. Tests compare the first entry to the package version and check the release tag on tagged builds.
