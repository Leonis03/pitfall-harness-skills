# Package Manager and Toolchain Cleanup

Per-manager cleanup commands, layout differences, and hardlink gotchas. Load this file
when cleaning `pnpm`, `npm`, `node`/`nvm`, `uv`, `pip`, or other language caches.

## Measure before and after

Hardlinked stores break naive `du` math: `pnpm`'s global virtual store and `uv`'s
`archive-v0` share inodes with unpacked files and cached environments. Summing separate
`du -sh` outputs double-counts the same bytes.

- Estimate deduplicated size with `du -csh <dirA> <dirB>`.
- Measure actual reclaimed space with `df -h /` (not summed `du` figures).
- Always run destructive commands with absolute paths, and verify tool versions afterwards.

---

## 1. pnpm

Check which layout is active before running anything:

```bash
pnpm -v
pnpm store path    # e.g. ~/.local/share/pnpm/store/v11
pnpm root -g       # e.g. ~/.local/share/pnpm/global/v11 (11+/12) or .../global/5 (<=10)
```

### pnpm 11+ / 12 (`global/v11` + `store/v11`)

`v11` is the layout format version; pnpm 12 keeps writing into it. Each globally installed
package lives in its own directory under `{PNPM_HOME}/global/v11/<hash>/` (1:1 with
`pnpm ls -g`), and global shims live in `{PNPM_HOME}/bin/`.

```bash
cd ~                         # avoid /mnt/c read-only EROFS probes on WSL
pnpm store prune -y          # prunes unreferenced store files AND stale store/v11/links versions
rm -rf ~/.cache/pnpm         # registry metadata cache (rebuilt automatically)
```

Measured on pnpm 12.21.0: `pnpm store prune -y` removed 58 packages from the global
virtual store, 7,895 files (~3.35 GiB), and all stale versions under `store/v11/links/`,
dropping `store/v11` from **5.2G to 1.3G**.

Legacy residue (only on machines upgraded from pnpm <=10, once verified unused):

```bash
grep -l 'global/5' ~/.local/share/pnpm/bin/* 2>/dev/null || echo "no shim references"
du -csh ~/.local/share/pnpm/global/5 ~/.local/share/pnpm/store/v10
rm -rf ~/.local/share/pnpm/global/5 ~/.local/share/pnpm/store/v10
```

> **Gotcha (pnpm 10+):** lifecycle scripts (`postinstall`) are skipped silently on
> global updates. Packages that fetch native binaries (such as Claude Code) can exit 0
> yet fail at runtime. Allowlist by package name when updating:
> `pnpm update -g --latest --allow-build=@anthropic-ai/claude-code`.

### pnpm <=10 (`global/5` + `store/v10`, common on older Windows setups)

Older versions pile superseded package directories inside `global/5/.pnpm/`. Deleting
the global dir alone frees nothing (hardlinks still exist in `store/v10`), and running
`pnpm store prune` first leaves old versions pinned.

Order matters:

1. Check active versions with `pnpm ls -g`.
2. Delete only confirmed old version directories (and matching platform packages) from
   `global/5/.pnpm/` (keep active versions and `node_modules`).
3. Run `pnpm store prune`.
4. Verify CLI versions and `pnpm ls -g`.

Do **not** reuse pnpm <=10 cleanup scripts against pnpm 11+/12: checking `global/5`
finds nothing while pruning `store/v11` leaves a false green check.

---

## 2. npm, npx, corepack, and nvm

Check for active `npx` processes before removing `~/.npm/_npx` (an MCP server launched
via `npx` may run out of it):

```bash
pgrep -af 'npx|_npx' || echo "no running npx processes"
npm cache clean --force          # "Recommended protections disabled" warning is normal
rm -rf ~/.npm/_npx               # only after confirming nothing is running from it
```

Optional Node caches (rebuilt on demand):

```bash
rm -rf ~/.cache/node/corepack ~/.cache/node-gyp
# Windows / when corepack is active:
# corepack cache clean
```

Node versions under `~/.nvm/versions/node/*`:

```bash
nvm ls
nvm current
# Remove unused versions only (check shell rc files and global tools first):
# nvm uninstall <old-version>
```

Project-level `node_modules/` directories are regenerable if a lockfile exists
(`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`).

---

## 3. uv (Python)

Inspect before cleaning:

```bash
uv cache dir
uv cache size
uv python list --only-installed
```

### Safe routine prune

Removes dangling cache entries and expired cached environments without touching active
references:

```bash
uv cache prune
```

### Selective cleanup (no `--keep` allowlist)

`uv cache clean [PACKAGE]...` takes **packages to remove** (a denylist). There is no
`--keep` flag. To preserve packages frequently used by `uv run --with` or `# /// script`
headers (for example `pymupdf`, `python-docx`, `matplotlib`, `numpy`, `pillow`):

1. Run `uv cache prune` first.
2. Remove large temporary or unneeded packages by name:

```bash
uv cache clean <pkg1> <pkg2> ...
# Example:
# uv cache clean opencv-python-headless onnxruntime python-pptx xlsxwriter
```

3. To drop the entire cache (fast to rebuild with a local/regional PyPI mirror):

```bash
uv cache clean
```

> **Note:** `~/.cache/uv/archive-v0/` shares hardlinks across cached environments and
> unpacked wheels. Individual `du -sh` outputs exceed the directory total; check
> `uv cache size` and `df -h /` after each step.

### Managed Python interpreters

Check `~/.config/uv/.python-version`, project `.python-version` files, and `.venv/pyvenv.cfg`
before removing any interpreter under `~/.local/share/uv/python/*`:

```bash
uv python list --only-installed
# Keep the pinned default version; uninstall only confirmed unused ones:
# uv python uninstall <old-version>
```

---

## 4. pip, conda, and pyenv

| Manager | Inspect | Clean command | Notes |
| --- | --- | --- | --- |
| `pip` | `du -sh ~/.cache/pip` | `pip cache purge` (or `rm -rf ~/.cache/pip`) | Wheel and HTTP cache |
| `conda` / `mamba` | `du -sh ~/.conda` | `conda clean --all -y` | Removes unused tarballs and package cache |
| `pyenv` | `pyenv versions` | `pyenv uninstall <old-version>` | Keep active/pinned versions |
| Project `.venv` | `find ~ -maxdepth 6 -name '.venv'` | `rm -rf /abs/path/.venv` | Verify `pyproject.toml` / `uv.lock` / `requirements.txt` exists first |

---

## 5. System package managers

Remember the dual-cache trap: check both `~/.cache/<manager>` and `/var/cache/<manager>`.
See [`routine.md`](routine.md) section 1 for `snap` hardlink and revision caveats.

| Manager | Cache path | Clean command |
| --- | --- | --- |
| `apt` (Debian/Ubuntu) | `/var/cache/apt/archives` | `sudo apt clean` |
| `dnf` / `dnf5` (Fedora) | `/var/cache/libdnf5` or `/var/cache/dnf` | `sudo dnf clean all` |
| `zypper` (openSUSE) | `/var/cache/zypp` | `sudo zypper clean --all` |
| `pacman` (Arch) | `/var/cache/pacman/pkg` | `sudo paccache -rk2` (keeps last 2 versions) |
| `apk` (Alpine) | `/var/cache/apk` | `sudo apk cache clean` |

---

## 6. Other language caches

| Toolchain | Path | Clean command | Gotcha |
| --- | --- | --- | --- |
| Rust (`cargo`) | `~/.cargo/registry`, `target/` | `cargo clean` (per project) | Keep `~/.cargo/bin` |
| Go | `~/go/pkg/mod`, `~/.cache/go-build` | `go clean -modcache` / `go clean -cache` | Files are `0444`; raw `rm -rf` needs `chmod -R u+w` first |
| Homebrew | `brew --cache` | `brew cleanup -s` | Removes stale downloads and old formulae |
| Gradle / Maven | `~/.gradle/caches`, `~/.m2/repository` | `rm -rf ~/.gradle/caches` | Re-downloaded on next build |

---

## 7. Verify after cleanup

```bash
df -h /
pnpm -v && pnpm ls -g
node -v && npm -v && npm ls -g --depth=0
uv -V && uv cache size
# Also smoke-test key globally installed CLIs (e.g. claude --version)
```
