<p align="center"><img src="data/icons/hicolor/scalable/apps/io.github.riyaniii.Chelsea.svg">
<h1 align="center">Chelsea</h1>
<p align="center">A home for your shows.</p>

chelsea-bridge is a fork & continuation of [chelsea](https://github.com/riyaniii/Chelsea), originally developed by [riyaniii](https://github.com/riyaniii).

Chelsea lets you discover and watch movies and series from your Stremio addons, with a beautiful libadwaita UI and a built-in player.
(If anyone can make a better app icon please hit me up)
## Features

- A beautiful libadwaita UI that works on desktops, tablets and phones
- Catalogs, search and title pages from any Stremio addon
- A built-in mpv player with subtitles, chapters, seek bar previews and skip intro
- Up Next, content advisories and a pause screen while you watch
- Torrent streaming built in
- Downloads with a queue, and a Stash of everything you downloaded, organised by a built-in Jellyfin server

Chelsea connects with [Stremio](https://www.stremio.com) and its addons, streams torrents with [Nuvio Engine](https://github.com/NuvioMedia/nuvio-engine), organises downloads with [Jellyfin](https://jellyfin.org), and plays everything with [mpv](https://mpv.io). The player is inspired by [Cine](https://github.com/diegopvlk/Cine).

### Installation
You can install Chelsea as a .dmg on macOS or an installer on Windows
<table>
  <tr>
  <td>
    <p>
      <a href="https://github.com/springcommit/chelsea-bridge/releases">
        <img src="assets/badges/github-stable.svg" height="120">
      </a>
    </p>
  </td>
  <td>
    <p>
      <a href="https://github.com/springcommit/chelsea-bridge/releases/latest">
        <img src="assets/badges/macOS.png" height="100">
      </a>
    </p>
  </td>
  </tr>
</table>

### Homebrew
On macOS you can also install Chelsea with [Homebrew](https://brew.sh):

```sh
brew tap springcommit/chelsea https://github.com/springcommit/chelsea-bridge
brew install --cask chelsea
```

Chelsea isn't signed by Apple, so if macOS refuses to open it, install it with `brew install --cask --no-quarantine chelsea`.

### Windows
Download the installer (`Chelsea-<version>-Setup.exe`) or the portable zip from the [latest release](https://github.com/springcommit/chelsea-bridge/releases/latest). Everything is bundled, so nothing else needs to be installed.

The installer isn't signed, so Windows SmartScreen may warn you the first time: click **More info**, then **Run anyway**.

## Screenshots

<img src="assets/Screenshots/home.png" width="100%">

<table>
  <tr>
    <td align="center">
      <img src="assets/Screenshots/details.png" width="100%">
      <br>
      <strong>Title Details</strong>
    </td>
    <td align="center">
      <img src="assets/Screenshots/player.png" width="100%">
      <br>
      <strong>Player</strong>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="assets/Screenshots/discover.png" width="100%">
      <br>
      <strong>Discover</strong>
    </td>
  </tr>
</table>

## Code of Conduct
This project follows the [GNOME Code of Conduct](https://conduct.gnome.org/)

## Special Thanks to
<table>
  <tr>
    <td>Diego Povliuk (for Cine, which the player is based on)</td>
  </tr>
  <tr>
    <td>Nuvio (for Nuvio Engine)</td>
  </tr>
</table>
