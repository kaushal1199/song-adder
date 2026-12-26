# Song Adder

Type a song name and it lands in your DJ music folder about 15 seconds later, as an MP3 with album art and tags. Made for djay Pro on a Mac: djay watches the folder, so there is nothing to import.

## Install (Mac)

You need [Homebrew](https://brew.sh). Then, in Terminal:

```bash
git clone https://github.com/kaushal1199/song-adder.git
cd song-adder
./install.sh
```

It asks which folder your songs should go into, installs what's missing (ffmpeg, Node, uv, yt-dlp), and builds a **Song Adder** app in the project folder. Double-click it to start. Keep the project folder where it is; if you move it, run `./install.sh` again.

In djay, go to **My Files**, click **+**, and add the same music folder. You only do this once.

## Use

- **Search:** type a song and press Enter to add the highlighted result. You can also paste a YouTube, YouTube Music or Spotify track link. Switch to **YouTube** for remixes and mashups.
- **Same name, different song:** each result shows whether you already have it, or have another song with that title. Nothing is overwritten.
- **Playlists:** paste public or unlisted YouTube playlist links. Each one becomes a folder, and songs you already have are not downloaded again. No sign-in needed.
- **Duplicates:** finds songs saved twice and moves the extra copies to the Trash.

When a song finishes, its title is on your clipboard: press ⌘F then ⌘V in djay to find it.

There is also a terminal command, `songadd "song name"`. Run `songadd --help` for more.

## If something breaks

- **Downloads suddenly fail:** YouTube changes often. Run `uv tool upgrade yt-dlp`.
- **Change the music folder:** run `./install.sh "/path/to/folder"`, then restart your Mac or quit the running server.
- **The app doesn't open:** look in `server.log` in the project folder.

Song Adder runs only on your own Mac. Please download only music you have the right to use, and follow YouTube's terms and your local copyright law.
