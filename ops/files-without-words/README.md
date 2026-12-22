# Files without words (Herdr gateway)

**Why.** An agent that puts a picture or another file in its reply folder and writes nothing between its markers gave the
person an error, and the file was lost. `extract_reply()` refuses an empty reply before anyone looks at the folder. It
happens on every installed line, on OpenBot 1.0.2 and later.

**What changes.** A turn with files and no words ends normally, with the files: as `send_file` calls where OpenBot offers the
tool, otherwise the picture inline and other files by upload. No sentence is made up, and no empty text message is sent.

**What stays, byte for byte.** Any reply with words, a turn with neither words nor files (same error, same waiting time), and
a reply that can't be matched to its request.

**When an empty reply counts.** All of these:
- the last marker pair on the screen is empty and surely the agent's own: the prompt's pair stands before it, or the prompt
  isn't on the screen any more;
- the agent's own transcript, where there is one, has no words for this request (it is asked first, as before);
- the agent is idle or done;
- the folder holds a file this caller can be given. Hidden, unfinished and the gateway's own files don't count, and a client
  key only gets pictures.

An agent that ends without writing any markers still gives today's error, also with a file in its folder: it could have been
interrupted, or have said something the gateway couldn't match.

**How.** `files_without_words_patch.py <dir holding bridge.py> [--check]` edits `bridge.py` only. It refuses on a missing or
doubled anchor and writes nothing then; `--check` never writes; a second run says "already patched". It restarts nothing.
It can go in the same window, and the same restart, as the pending updates. The order with `ops/browser-first` doesn't matter.

| Line | `bridge.py` before | after |
|---|---|---|
| c6bbd1d, installed | `ccfd41ee2127be7ca3938114a619966ae44e0a44d7169057da9c10cb2869edc8` | `786897033bb71375b0cd918c425960fd551d1f6a160296902cfe9da8b9b45d24` |
| c6bbd1d, pending (#144, #145) | `515a2259e6701c04afdb75d413c077e689a94a78d6317f8e2cad5fbf212e5168` | `5dcd17ccddbf951bd5f15f14b020c1dc4dcbeebcc84f5159b67e11cae41d1ec9` |
| 0bc49eaa, installed | `33ac12193d1264a17dc3b4ce99a17ba36d55093d8c17213e4a437507eb7ed5ee` | `0846a5d4b46183afd2fa1921e4124350a92198d87886ea5715c099a79259d563` |
| 0bc49eaa, pending (#142, #146) | `1be80f9163d5fcb49bc4cb59337bc44c80468f190cd861be72de5adfd3b18cdc` | `428d49f2465e7d54dc04de39aafa36e525556fa1852f8fcf66fbf8a432dd110e` |
| f54c942, installed | `4a9cef3544789c3f4b9667f737701f7e15d7af5f405c30db1c5a4e26c037e7f2` | `a9b0c19c0718262ad1e2b9d906989ef12c1133b7d934874bf23861f31b785264` |
| f54c942, pending (#141, #147) | `32acb57e4d08596c6149f8038796957ed0baa3f532b689b589796e10a2801823` | `ea7d0817a36d651052e740fb343689e3491a2e3e1b829244d29cf3722782835e` |
| 4d13534, installed | `9b340e160d9a08e388bac6302819258e6292d9b2802d015e95824528790e9ff2` | `8585da6490732284e2bd237bc618059fa0f2ee7e67e063dc18fe7772132902ef` |
| 4d13534, pending (browser first) | `ef752d020a1dd5d117fedaca1404125226e0aa1e4e928e739ea4f44f7be37dd4` | `1e0109dd110ee62aa218c6dce2a493b98185eb4fa40215a9c52614084b946322` |
| 20a4409, installed | `7bde442c85b1e1891c247d806fde45a3858f87327f89a387c071340c20e811f5` | `f1eb4c4b359f3be3ea0e1267a023a9c9f2bc50c87a87036aa2b5917612c682b6` |
| 20a4409, pending (browser first) | `b1a9d345a05f84225ead2ef3d0289e5742afdeb563c6503bec79fa346e89f3a4` | `545a06bbdbfe33b33b51d59fcc00704f6dc64267f58d9008379e35742f9147b7` |

The 20a4409 line has no `send_file` code, so its files go by upload only, which OpenBot 1.3.x doesn't have.

**Tests.** `python3 -I ops/files-without-words/test_files_without_words_patch.py`, from the repository root (needs the git
history). They run the real gateway code of all ten forms on its own fake Herdr, before and after.
