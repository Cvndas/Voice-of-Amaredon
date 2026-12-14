# Voice of Amaredon

A small reading app for the Mac, for speeches, scripts and anything else you read out loud, and for reading EPUB books. Open a `.md` or `.txt` file, press **P**, and the window shows one paragraph at a time, with a faded preview of the next one below it. Press **Space** when you're done with a paragraph. No microphone is needed: you decide when to move on.

- Each text you read is a **project** with its own name, settings, place and difficulty ratings. Open projects are tabs; all projects are listed on the **Home** screen.
- Read the paragraphs **Linear**, in **Reverse**, or **Shuffled**.
- Short paragraphs are **joined** with the ones after them, so headings and one-liners don't get a screen of their own.
- **Click a word** while reading to look it up in the **Study** panel.
- **Spell Check** underlines spelling and grammar problems; click one to fix it.
- Fix a typo on the spot: **E** edits the paragraph on screen, **Esc** saves it to the file.
- Rate each paragraph **Easy**, **Normal** or **Hard** while reading (keys **1**, **2**, **3**), and play only the paragraphs of one difficulty.
- A **progress bar** shows how far you are, and the **time left** is estimated from how fast you read your last three paragraphs.
- When you finish the last paragraph, play mode ends by itself and shows how long the reading took.
- **Fullscreen** (**F**) and **Hide UI** (**H**) leave nothing but the text and a slim top bar.

Everything is one Python file, `voice_of_amaredon.py`. You don't compile anything.

![Voice of Amaredon with the Everforest theme, reading an EPUB book chapter by chapter in Continuous mode, with the chapter chooser on the left and a spelling underline in the text](screenshot.png)

---

## Requirements

- **macOS**
- **Python 3.9 or newer.** To check, open Terminal and run:

  ```
  python3 --version
  ```

  If Python is missing, macOS offers to install it. You can also install it from [python.org](https://www.python.org/downloads/macos/) or with Homebrew (`brew install python`).
- **An internet connection for the first install.**

---

## Install

1. Download `voice_of_amaredon.py`, or clone this repository.
2. Open **Terminal** and run:

   ```
   python3 [path to voice_of_amaredon.py] --install
   ```

   Replace `[path to voice_of_amaredon.py]` with where the file is on your Mac. The easiest way is to type `python3 `, drag the file onto the Terminal window to fill in its path, and then type ` --install`.
3. Wait about a minute while it sets up. When it's done, **Voice of Amaredon** opens on its own.

The app is installed in the **Applications** folder inside your home folder (`~/Applications`). From now on you can start it from Spotlight, Launchpad or Finder, and drag it to your Dock to keep it there.

---

## Using it

1. On the **Home** screen, click **+ New project…** (or **+** in the tab bar) and choose one or more `.md` or `.txt` files. Each becomes a project, named after its file, and opens in its own tab.
2. On the left, choose the **Order**, which paragraphs to **Play** (all, or one difficulty), the **Text size** and **Text brightness** of the reading text, and when paragraphs are **joined**. The list on the right shows the paragraphs in reading order, with the number of words and an estimated reading time.
3. Press **P** (or **Play**). To start somewhere else, click that paragraph in the list.
4. Read the paragraph on screen, then press **Space** for the next one. **Backspace** goes back one.
5. After the last paragraph, play mode ends by itself.

### EPUB books

Choose an `.epub` file for a project (with **+ New project…** or **Replace…**) to read a book at your own pace.

- Books are read in **Continuous** mode only, **one chapter at a time** (so even very big books stay fast), scrolled with the arrow keys, Page Up / Down, Space and the scroll wheel. At the end of a chapter, Page Down (or Space, or →) goes on to the next one, and Page Up (or ←) at the top goes back to the end of the previous one; the buttons at the top and the end of a chapter do the same. Very long chapters, and books without chapters, are shown in parts of at most 300 paragraphs. Order, Play, joining and difficulty don't apply to books.
- When you're not reading, the book's **chapters** are listed, with their length; click one to start reading there. While reading, **Chapter** on the left jumps to another chapter, and follows along as you scroll. The bar at the bottom shows the chapter you're in.
- The project is named after the book's title.
- Books are **read-only**: there's no edit mode, and Spell Check (which checks the chapter you're reading) shows problems and suggestions but doesn't change the book. Looking up words in the Study panel works as usual.
- Headings, bold and italics come along; images, footnotes and the book's own navigation pages are left out.
- Copy-protected (DRM) books, as bought in stores like Apple Books or Kindle, can't be read; DRM-free EPUB files work.

### Projects and the Home screen

A project is one text file plus everything that belongs to reading it: its name, the order, joining, text size and brightness, your place in the reading and the difficulty ratings.

- **Home** (the first tab) lists all projects, most recently opened first. Click one to open it in a tab. Long lists scroll.
- **Closing a tab** (×) only closes it; the project stays on the Home screen with everything in it.
- **Deleting a project:** the × on its row on the Home screen. The app asks first. The text file itself is never deleted.
- **Name:** a new project is named after its file. Change it under **Project** at the top left; the tab follows. As long as you haven't renamed it, the name follows the file when you change the file.
- **Changing the file:** **Replace…** under **File**. The app asks first, because the reading then starts over. Difficulty ratings stay for paragraphs whose text is the same in the new file. (Pointing a project at a file that went missing, with **Locate…**, doesn't ask.)
- New projects start with the order, joining, size and brightness you set last.

### Text size and brightness

Two sliders on the left change only the text you read in play mode (the current paragraph, the preview of the next one, and the text in edit mode); the list, the controls and the rest of the window stay as they are. Both apply right away, also while reading.

- **Text size:** 14 to 120 pixels (30 to start with).
- **Text brightness:** 100% (full) down to 10%, for a dim room or a softer look. The next-paragraph preview and the text in edit mode dim along with it (the edit box and cursor stay fully visible).

Each project keeps its own size and brightness.

### What counts as a paragraph

A paragraph is the text between **empty lines**. A line with only spaces or tabs counts as empty, and several empty lines in a row count as one break. Single line breaks inside a paragraph are kept as they are in the file.

### Reading modes: Chunked and Continuous

Choose the **Mode** of a project on the left.

- **Chunked** (the default): one paragraph, or group of joined paragraphs, at a time, with a preview of the next one. **Space**, **↓** or **→** goes to the next, **Backspace**, **↑** or **←** back. Order, Play (difficulty runs), joining, rating, edit mode and the time estimate from your last three paragraphs all belong to this mode.
- **Continuous:** the whole text in one long page, in the order of the file, at the reading text's size, font and brightness. Scroll it yourself with the **arrow keys**, **Page Up / Page Down** (or **→ / ←**, or **Space** / **Shift-Space**), **Home / End**, or the scroll wheel. The arrow keys and Page Up / Down scroll smoothly, also when you hold them. **Page Up / Down scroll** on the left sets how far a page goes: 100% (the default) is most of the window, down to 10%. **Scroll speed** sets how fast the smooth scrolling glides, from 1× (the default) to 2×. The bar at the bottom shows how far you are, by words. (The time estimate is only shown in Chunked mode, where your speed is measured.) Order, Play and joining don't apply, so they're greyed out, and rating is done in Chunked mode. **E** opens the whole text in one editor, scrolled to where you were, with the cursor at the start of the paragraph you were reading (or, if you clicked a word, with that word selected). **Esc** saves the file, and reading goes on at the paragraph where the cursor is. Reaching the end doesn't stop the reading; press **P** or **Esc** when you're done.

In Chunked mode, **Position** sets where the paragraph sits while reading: **Centered** (the default), in the middle of the window so you look straight ahead, with the next-paragraph preview below it; or **Top**. A paragraph taller than the window starts at the top and scrolls.

**Auto scroll** (Continuous mode): click **▶ Auto scroll** in the bar at the bottom (or press **A**) and the text scrolls slowly by itself, starting where you are. The slider next to it sets the speed, from 2 to 50 lines per minute (20 to start with); it changes the speed right away, also while scrolling, and each project remembers its own. You can still scroll yourself while it runs (it goes on from there). The text moves smoothly, by fractions of a pixel, even at slow speeds. It waits while the Study panel is open (the button is greyed out then) and while you scroll with the keys, the wheel or the trackpad, goes on into the next chapter of a book, and stops at the end of a text, when you press the button or **A** again, or when you pause the reading.

Each mode remembers its own place, so switching modes doesn't lose either. The mode can't be changed while reading (pause first).

### Joining paragraphs

A heading or a one-liner like "Thank you." on a screen of its own is awkward to read out. So, starting from a paragraph, the paragraphs after it are added to the same screen **as long as the total stays below 30 words**. The paragraph that would reach the limit starts the next screen. A paragraph of 30 words or more always has a screen of its own.

For example, with paragraphs of 3, 10, 32, 2, 3 and 14 words: 3 + 10 go together (13); 32 is on its own; 2 + 3 + 14 go together (19).

- The joined parts stay visibly apart on screen; together they count as one paragraph for Space, Backspace, the progress and the difficulty.
- Joining happens on the order of the file, **before** reversing, shuffling or choosing a difficulty, so only paragraphs that follow each other in the text are joined.
- Change the number under **Join paragraphs** for each project; **0** turns joining off. Changing it starts the reading over, and it can't be changed while reading (pause first).

In `.md` files, headings, **bold**, *italics*, `code` and quotes are shown formatted, and links show only their text. A heading on its own, with empty lines around it, is a paragraph of its own (and usually short enough to be joined with the text after it).

### Keys

| | |
|---|---|
| **P** | Play, pause, or resume |
| **↑ ↓ / Page Up, Page Down (or → ←) / Home, End** | Scroll (Continuous mode) |
| **A** | Auto scroll on or off (Continuous mode) |
| **Space** / **↓** / **→** | Next paragraph (after the last one: finish); in Continuous mode, scroll |
| **Backspace** / **↑** / **←** | Previous paragraph (Chunked mode) |
| **E** | Edit the paragraph on screen (only while reading) |
| **1** / **2** / **3** | Rate the paragraph on screen Easy / Normal / Hard (press the same key again to clear it) |
| **F** | Fullscreen |
| **H** | Hide or show the controls |
| **Esc** | Save an edit; otherwise close the Study panel; otherwise leave fullscreen; otherwise pause the reading |
| **Click a word** | Look it up in the Study panel (while reading); an underlined word: see and fix the problem |

### Order

| | |
|---|---|
| **Linear** | First paragraph to last |
| **Reverse** | Last paragraph to first |
| **Shuffled** | A new random order each time you start a reading from the beginning |

The order can only be changed while the reading is paused. Changing it starts the reading over.

### Study panel: looking up a word

While reading (Chunked or Continuous), **click a word**. The **Study** panel opens on the right with its definition, and the word is marked in the text. Click another word to look that one up; the panel stays open while you read on. **Esc** or **×** closes it (Esc closes the panel first, before it pauses the reading). Selecting text by dragging doesn't look anything up.

- Definitions come from your **Mac's own dictionaries**, the same ones the Dictionary app uses (choose them in Dictionary → Settings). This works offline, and finds forms like "running" under "run". **Open in Dictionary** shows the full entry in the Dictionary app.
- When the Mac's dictionaries have nothing for a word, the app asks a free online English dictionary ([dictionaryapi.dev](https://dictionaryapi.dev)); then only that word is sent over the internet.
- A long definition scrolls on its own. Below it, **Synonyms** lists other words with the same meaning, grouped by part of speech; click one to look that word up. Synonyms come from the free [Datamuse](https://www.datamuse.com/api/) word service (or the online dictionary above when Datamuse has none), so they need an internet connection: only the word is sent.

### Spelling and grammar

Both use your Mac's own checker (the one TextEdit uses), offline, in the languages set up on your Mac.

- **In edit mode** it's always on: spelling mistakes get a red underline and grammar problems a green one while you type. Right-click an underlined word for suggestions.
- **While reading**, **Spell Check** in the top bar (on by default) underlines problems in the reading text the same way. Click an underlined word: the Study panel shows the problem and its suggestions.
  - Click a suggestion to **fix** it. The change is written into the file the same safe way as edit mode (a backup first, never overwriting changes made in another app).
  - **Ignore** hides it in this project, for example names like Ori that no dictionary knows. For spelling, every occurrence of that word is ignored.
  - Problems that cross formatting (like a word in **bold**) are fixed in edit mode instead.
- Markdown symbols (#, **, links) aren't checked. The Mac's grammar checking catches the basics (repeated words, some agreement and capitalization mistakes); it isn't a full grammar tool.

### Editing a paragraph

While reading, press **E** to edit the paragraph on screen (in Continuous mode: the whole text); this is the only way into edit mode. If you clicked a word first (the one marked for the Study panel), that word is selected in the editor, ready to retype. Change the text, then press **Esc**: the change is saved to the file, and you're back to reading.

- In Chunked mode, while you edit, the timer for that paragraph is reset and stopped; after the edit, it starts over from zero. The edited paragraph could be completely different, so its earlier reading time doesn't count.
- An empty line in your edit starts a new paragraph; removing all the text removes the paragraph. Your place in the reading is kept, also in shuffled and difficulty runs. The joining is redone, so the edited text may end up on the same screen as a neighbor.
- The edited paragraph keeps its difficulty rating. (In Continuous mode, ratings stay for every paragraph whose text you didn't change.)
- Only the edited text changes in the file. Its encoding (UTF-8, UTF-16, Latin-1), line endings and everything else stay exactly as they were.
- **Backups:** before each save, the previous version of the file is copied to `~/Library/Application Support/Voice of Amaredon/backups`, with the date and time in its name. The newest 200 are kept.
- If the file was changed by another app since it was opened (for example in your text editor), the edit is **not** saved, so the other change isn't overwritten. The same goes for read-only files. The message says so; copy your text if you need it, and press Esc again to discard the edit.
- While editing, keys type text as usual, and switching tabs or pausing waits until you press Esc. Closing the window while an edit is open asks first.

### Difficulty

Every paragraph starts as **Not set**. While reading, press **1** (Easy), **2** (Normal) or **3** (Hard) to rate the paragraph on screen, or click the buttons above the progress bar. Pressing the key of the rating it already has clears it. The list shows each paragraph's rating, and the left side counts them.

Under **Play**, choose what a run reads:

| | |
|---|---|
| **All paragraphs** | Everything (the default) |
| **Easy only** / **Normal only** / **Hard only** | Only the paragraphs with that rating, for example to practice the hard ones |
| **Not rated only** | The paragraphs you haven't rated yet |

Order, progress and time left apply to the run: a hard-only run of 4 paragraphs goes from 1 to 4. Changing the rating of a paragraph during a run doesn't remove it from that run.

Ratings belong to the project and are kept when you close its tab or change the joining. They belong to each paragraph's text, so editing one paragraph only clears the rating of that paragraph. On a joined screen, a rating applies to all its parts; if the parts have different ratings, the screen counts as the hardest one.

### Progress and time left

The bar at the bottom shows how much of the text you have read, by words. The **time left** uses your speed over the **last three paragraphs**: the words in them divided by the time you spent on them. Until you have read one paragraph, it uses your speed from last time (150 words per minute at the very first reading).

Some things don't count towards your speed:

- Paragraphs you skip within less than half a second.
- Time while the window is minimized or hidden.
- Going back with Backspace.

### Pausing and continuing

Pausing (**P** or **Esc**) keeps your place, also when you close the app. Everything is saved as you go, so you can close the window at any moment, even in the middle of a reading. The tab shows how far you are, for example **56%**, and **Resume** continues there. **Start over** begins again from the first paragraph (with a new order, if shuffled). If the file is edited so that it has a different number of paragraphs, the reading starts over.

### Fonts

Next to **Theme** at the top right:

- **Font** sets the font of the whole window. **System font (default)** is the Mac's own font, used until you choose another.
- **Reader** sets the font of the reading text: the current paragraph, the next-paragraph preview and the editor of edit mode.
- **⇄ Sync** (on by default) makes the reading text use the window's font; the **Reader** dropdown is greyed out while it's on. Turn it off to give the reading text a font of its own; it starts at the font it had, so nothing changes until you pick another.

Both lists show the fonts installed on your Mac. These settings are for the whole app, like the theme. A chosen font that has since been removed is marked "(not installed)", and the system font is used instead.

### Themes

Choose a theme at the top right. Besides **Default** (which follows your Mac's light or dark mode), **Witness** and **Covenant**, there are five soft, low-contrast dark themes after popular code-editor color schemes: **Gruvbox**, **Everforest**, **Nord**, **Solarized Dark** and **Rosé Pine Moon**.

### If a file changes, goes missing or can't be read

When you come back to the app's window, it checks its files. Edited files are read again.

If a file can't be used, its tab gets a red **!** and the tab says what's wrong:

| Message | What happened |
|---|---|
| **The drive “…” is not connected.** | The file is on an external drive that isn't plugged in. Plug it in and the file is picked up by itself. |
| **The file was moved, renamed or deleted.** | Put it back, or click **Locate…** to point the tab at its new place. |
| **The folder it was in no longer exists.** | The same, for a whole folder. |
| **There is now a folder with this name instead of a file.** | Click **Locate…** to choose the right file. |
| **macOS doesn't allow Voice of Amaredon to read this file.** | Allow it in System Settings → Privacy & Security → **Files and Folders**, or fix the file's permissions in Finder (File → Get Info → Sharing & Permissions). |
| **This doesn't look like a text file.** / **This file is too big.** | Choose a `.md` or `.txt` file (up to 20 MB). |

After fixing the problem, click **Try again**, or simply switch back to the app's window. Your place in the reading is kept meanwhile.

If a file goes away **while you're reading it**, the reading doesn't stop. The text is already loaded, so you can finish your speech; a red note at the bottom says what happened, and the tab shows the message once you pause or finish.

---

## Updating to a new version

1. Close the app's window (or press Cmd+Q).
2. Run the install command again with the new file:

   ```
   python3 [path to voice_of_amaredon.py] --install
   ```

Your projects, open tabs, reading positions, settings, speed and theme are kept. Tabs from versions before projects become projects automatically, with their ratings.

---

## Where things are stored

| What | Where |
|---|---|
| The app | `~/Applications/Voice of Amaredon.app` |
| Your settings (projects with their positions and difficulty ratings, open tabs, speed, theme) | `~/Library/Application Support/Voice of Amaredon/configuration.json` |
| The app's private Python environment | `~/Library/Application Support/Voice of Amaredon/python-environment` |
| Backups of files from before an edit | `~/Library/Application Support/Voice of Amaredon/backups` |
| Log file (useful when something goes wrong) | `~/Library/Logs/Voice of Amaredon.log` |

Your text files are only changed when you edit a paragraph (E), and a backup is made first.

---

## Uninstall

Delete these and the app is gone completely:

- `~/Applications/Voice of Amaredon.app`
- `~/Library/Application Support/Voice of Amaredon`
- `~/Library/Logs/Voice of Amaredon.log`

---

## Troubleshooting

**Space or Backspace does nothing.**
These keys only work in play mode. Press **P** first.

**A file shows strange characters.**
The app reads UTF-8 (the usual encoding), UTF-16 (with a byte order mark) and Latin-1. Save the file as UTF-8 in your text editor.

**The app doesn't open, or closes right away.**
Check the log file at `~/Library/Logs/Voice of Amaredon.log`. Running the install command again usually fixes a broken setup.

---

## Command-line options

You don't need these for normal use.

```
python3 voice_of_amaredon.py --install                 Install the app and open it
python3 voice_of_amaredon.py --install --no-open       Install without opening
python3 voice_of_amaredon.py --install-directory /Applications
                                                       Install somewhere other than ~/Applications
python3 voice_of_amaredon.py                           Run without installing
python3 voice_of_amaredon.py --browser                 Run in a browser tab instead of the app's own window
```
