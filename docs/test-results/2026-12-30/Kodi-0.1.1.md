# Kodi playback checks for 0.1.1

## Baseline

The 0.1.0 ZIP from [server 0.8.0](https://github.com/cmgfender/factrack-server/releases/tag/v0.8.0) passed its archive integrity check. The service, title helper, settings, English strings and manifest matched the server 0.8.1 checkout. The [server release run](https://github.com/cmgfender/factrack-server/actions/runs/52845639864) passed all four existing Kodi tests. They cover matching, subtitle names, fact selection and packaging without launching Kodi.

## Playback problems

- A stream with a known movie ID lost all facts when the player could not list its directory. Reproduced with simulated HTTP and plugin paths. The original loader attempted two NFO reads and one directory listing per stream. With a successful listing the same movie loaded one fact. With a listing exception it loaded none. Splitting the folder at the first slash before checking for a URL scheme made the test accept every nonempty folder.
- Session identity was just the path. A response from a previous play of the same video could still replace the current facts.
