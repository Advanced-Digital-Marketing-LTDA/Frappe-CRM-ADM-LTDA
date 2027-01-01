"""Judging a shell command before it runs."""
import os
import re
import shlex

from .catalog import Violation

ENV = {
    "PROPTEST_CASES": 8, "PROPTEST_RNG_SEED": 10, "PROPTEST_DISABLE_FAILURE_PERSISTENCE": 9,
    "HYPOTHESIS_PROFILE": 8, "FC_SEED": 10, "FC_NUM_RUNS": 8, "INSTA_UPDATE": 5, "INSTA_FORCE_PASS": 3,
    "UPDATE_EXPECT": 5, "UPDATE_GOLDEN": 5, "UPDATE_SNAPSHOTS": 5, "HUSKY": 26, "LEFTHOOK": 26, "LEFTHOOK_EXCLUDE": 26, "SKIP_HOOK": 26, "SKIP_HOOKS": 26,
    "CARGO_MUTANTS_EXCLUDE": 14,
}
FLAGS = {
    "--no-verify": 26, "--snapshot-update": 5, "--updateSnapshot": 5, "--update-snapshots": 5,
    "--force-update-snapshots": 5, "--reruns": 13, "--retries": 13, "--retry": 13, "--hypothesis-seed": 10,
    "--rng-seed": 10, "--seed": 10, "--hypothesis-profile": 8, "--passWithNoTests": 14, "--no-run": 15,
    "--ignoreConfig": 14, "--no-typecheck": 14, "--skipLibCheck": 14, "--no-coverage-threshold": 14,
}
WRITERS = {"rm", "mv", "cp", "tee", "truncate", "shred", "install", "ln", "dd", "sed", "perl", "chmod", "rsync"}
SHELLS = {"bash", "sh", "zsh"}
SEPARATORS = {";", "&&", "||", "|", "&", "\n", "(", ")"}
# Words that can stand before a command in the same shell.
OPENERS = {"{", "}", "!", "if", "then", "elif", "else", "fi", "while", "until", "do", "done", "time", "command", "builtin"}
TEST_WORD = re.compile(r"\b(test|pytest|jest|vitest|nextest|mutants|mutmut)\b")
# A folder in a path or an address, with its slash. It is looked for only where a name starts, so a long word costs one look.
_FOLDER = re.compile(r"""(?<![^\s/'"=])([^\s/'"=]+)/""")


# What the shell sets apart as it reads: quoted text, comments and here-documents, whichever starts first.
# bash's $'...' becomes an ordinary quoted word. A # right after an escaped character is part of a word.
_APART = re.compile(r"""\$'(?P<ansi>(?:\\.|[^'\\])*)'|(?P<kept>\$\$|'[^']*'|"(?:\\.|[^"\\])*"|\\.\#*)|"""
                    r"""(?<![^ \t\n;&|()])#[^\n]*|"""
                    r"""(?<!<)<<-?[ \t]*(?P<q>['"]?)(?P<end>\w+)(?P=q)(?P<rest>[^\n]*)\n.*?^\s*(?P=end)\s*$""", re.S | re.M)


def _strip_text(command):
    """The command in plain quotes, without its comments and the bodies of its here-documents."""
    return _APART.sub(lambda m: shlex.quote(re.sub(r"\\(.)", r"\1", m["ansi"])) if m["ansi"] is not None
                      else m["kept"] or _strip_text(m["rest"] or ""), command)


# The number of the stream that a redirect is for, and streams that are joined or closed, as in 2>&1 or >&-.
# Neither names a file, and both would read as words. Quoted text is kept.
_STREAMS = re.compile(r"""(?P<kept>'[^']*'|"(?:\\.|[^"\\])*"|\\.)|(?<![^\s;&|()<>])\d+(?=[<>])|"""
                      r"""[<>]&[ \t]*(?:\d+-?|-)(?=[\s;&|()<>`]|$)""", re.S)


def segments(command, skip=()):
    """[(words, redirect targets, separator that follows)] for each simple command.

    What < or <<< hands to a command is one of its words, unless `skip` holds that sign."""
    text = _STREAMS.sub(lambda m: m["kept"] or " ", _strip_text(command)).replace("\n", " ; ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.commenters = ""
    lexer.whitespace_split = True
    found, words, targets, redirect, skipped = [], [], [], False, False
    # The lexer joins neighbouring punctuation, as in ");". Take brackets apart so each one separates.
    # A command in <( ) or >( ) is a command of its own.
    tokens = (part.lstrip("<>") if part.endswith("(") else part for token in lexer
              for part in (re.findall(r"[<>]?\(|&?[<>][<>&|]*|&&|\|\||;;|.", token)
                           if set(token) <= set("();|&<>") and set(token) & set("()") else [token]))
    for token in tokens:
        if token in SEPARATORS or token == "|&":
            found.append((words, targets, token.replace("|&", "|")))
            words, targets, redirect, skipped = [], [], False, False
        elif set(token) <= set("<>&|") and set(token) & set("<>"):
            redirect, skipped = ">" in token, token in skip
        elif redirect:
            targets.append(token)
            redirect = False
        elif skipped:
            skipped = False
        else:
            words.append(token)
    found.append((words, targets, ""))
    return found


READERS = {"cat", "head", "tail", "wc", "ls", "grep", "cd"}
GIT_READERS = {"status", "log", "show", "diff", "ls-files", "ls-remote"}
# Options, in any shortened form git accepts, that write a file or run a program.
GIT_ACTS = ("--ou", "--ext", "--exe", "--up")
GH_READS = {"--jq", "-q", "--paginate", "--include", "-i", "--silent", "--slurp", "--template", "-t"}
# Text that can run another command, or that only the shell can finish reading: here-documents, continued lines, $'\...'.
UNSETTLED = re.compile(r"\$\(|`|[<>]\(|<<|\\\n|\$'[^']*\\")
# In single quotes the shell leaves $ and { alone. They get stand-ins there, so the ones it may fill in stand out.
_QUOTED = str.maketrans("${", "\ue000\ue001")
_UNQUOTED = str.maketrans("\ue000\ue001", "${")
# Options of find and rg that write a file or start a program. In rg, z counts unless it belongs to another option's value.
FIND_ACTS = re.compile(r"-(?:exec|ok)(?:dir)?|-delete|-fls|-fprint[f0]?")
RG_ACTS = re.compile(r"(?s)--(?:pre|hostname-bin)(?:=.*)?|--search-zip|-[^-ABCEMTdefgjmrtz]*z.*")
# What can start a program or write a file in awk: system(), a single |, >, and gawk's @ and extension().
AWK_ACTS = re.compile(r"system|extension|[@>]|(?<!\|)\|(?!\|)")
# sed commands that print, delete from the output or stop, each with the lines it is for.
_LINE = r"(?:\d+|\$|/(?:\\.|[^\\/])*/)"
_PRINT = rf"(?:{_LINE}(?:,[+~]?{_LINE})?)?!?[pdq=]"
SED_PRINTS = re.compile(rf"{_PRINT}(?:[;\s]+{_PRINT})*[;\s]*")
SED_SWITCHES = re.compile(r"-[nErsuz]+|--(?:quiet|silent|regexp-extended|separate)")


def _sed_prints(args):
    """True when sed gets only scripts that print, and no option that is not known to be safe."""
    scripts, others, after_e = [], [], False
    for word in args:
        if after_e:
            scripts.append(word)
            after_e = False
        elif re.fullmatch(r"-[nErsuz]*e", word):
            after_e = True
        elif not word.startswith("-"):
            others.append(word)
        elif not SED_SWITCHES.fullmatch(word):
            return False
    return all(SED_PRINTS.fullmatch(script) for script in scripts or others[:1] or [""])


def _awk_prints(args):
    """True when awk gets its program in the command, and the program can only print."""
    while args and args[0].startswith("-"):
        if args[0][:2] not in ("-F", "-v"):
            return False
        args = args[1 if args[0][2:] else 2:]
    return bool(args) and not AWK_ACTS.search(args[0])


# Programs that read, each with what tells whether these words keep it to reading.
SEARCHERS = {
    "stat": lambda args: True,
    "find": lambda args: not any(FIND_ACTS.fullmatch(w) for w in args),
    "rg": lambda args: not any(RG_ACTS.fullmatch(w) for w in args),
    "sed": _sed_prints,
    "awk": _awk_prints,
}


def _reads(words, targets):
    """True when a simple command can only read. Anything not known to be safe is not."""
    if set(targets) - {"/dev/null"} or any(w and set(w) <= set("();<>|&") for w in words):
        return False
    program, args = words[0], words[1:]
    if program in READERS:
        return True
    # The shell can turn these into options that are not in the text.
    if any("$" in w or "{" in w for w in args):
        return False
    args = [w.translate(_UNQUOTED) for w in args]
    if program in SEARCHERS:
        return SEARCHERS[program](args)
    if program == "git":
        acts = GIT_ACTS + (("--u",) if args[:1] == ["ls-remote"] else ())
        return bool(args) and args[0] in GIT_READERS and not any(w.startswith(acts) for w in args)
    return words[:2] == ["gh", "api"] and all(w.split("=", 1)[0] in GH_READS for w in args if w.startswith("-"))


def _reading(command):
    """For each simple command, whether it can only read."""
    if UNSETTLED.search(command):
        return [False for _ in segments(command)]
    marked = _APART.sub(lambda m: m[0].translate(_QUOTED) if m[0].startswith("'") else m[0], command)
    return [_reads(words, targets) if words else not targets for words, targets, _ in segments(marked)]


def reads_only(command):
    """True when nothing in the command can write a file, run a test or start another program."""
    return all(_reading(command))


def opening(words):
    """The words that open a simple command before its program: assignments, and shell words such as `then`."""
    return next((i for i, w in enumerate(words) if w not in OPENERS and not re.match(r"\w+=", w)), len(words))


# Commands of gh and git that start no program named in the call. An alias cannot take their names.
GH_TALKS = frozenset("""api auth browse cache gist issue label org pr project release repo ruleset run search secret status
variable workflow""".split())
GIT_TALKS = frozenset("""add blame branch checkout cherry-pick clean clone commit describe diff fetch init log ls-files
ls-remote merge merge-base mv pull push rebase reflog remote reset restore rev-list rev-parse revert rm show stash status switch
tag worktree""".split())
# Options, in any shortened form, and variables that hand these programs another one to start.
_HANDS = re.compile(r"--(?:u(?:p(?:l[\w-]*)?)?|rece[\w-]*|e|ex[\w-]*|conf[\w-]*|use-askpass)(?:=|$)|ext::")
_HANDS_HERE = {"rebase": re.compile(r"-\w*x"), "clone": re.compile(r"-\w*[uc]|--te"), "init": re.compile(r"--te")}
_HELPER = re.compile(r"\w*(?:PAGER|EDITOR|VISUAL|BROWSER|SSH|SSH_COMMAND|PROXY_COMMAND|ASKPASS|DIFF|CONFIG_\w+)=")


def _only_talks(words):
    """True for a program that fetches, sends or keeps history, unless this call hands it a command to run."""
    start = opening(words)
    program, args = os.path.basename(words[start]) if words[start:] else "", words[start + 1:]
    if any("$(" in w or "`" in w for w in words) or any(_HANDS.match(w) for w in args):
        return False
    if any(_HELPER.match(w) and TEST_WORD.search(w) for w in words[:start]):
        return False
    if program == "gh":
        # What follows -- in gh repo clone goes to git clone.
        passed = args[args.index("--"):] if "--" in args else []
        return bool(args) and args[0] in GH_TALKS and not any(_HANDS_HERE["clone"].match(w) for w in passed)
    if program == "git":
        # Any other option ahead of the subcommand can set an alias.
        while args[:1] in (["-C"], ["--no-pager"], ["-P"]):
            args = args[2 if args[0] == "-C" else 1:]
        if not args or args[0] not in GIT_TALKS:
            return False
        here = _HANDS_HERE.get(args[0])
        return not (here and any(here.match(w) for w in args[1:]))
    return program in ("curl", "wget")


def _names_test(words):
    """True when the words name a test runner or a script called after a test.

    A folder on the way counts only when its whole name says so: test/run.sh does, test-tools/build.sh does not."""
    return bool(TEST_WORD.search(_FOLDER.sub(lambda m: m[0] if TEST_WORD.fullmatch(m[1]) else "", " ".join(words))))


# Programs that run what they are piped when a lone - or nothing but options follows them.
INTERPRETERS = {"python", "python3", "node", "ruby", "perl", "php"}
# Programs that start another one with the names they are piped, and their options that take the next word.
HANDERS = {"xargs", "parallel"}
_TAKES_NEXT = re.compile(r"-[adEIjLnPs]")
# Programs that start the one named after their own options, and leave it what they are piped.
WRAPPERS = {"chroot", "doas", "env", "exec", "flock", "ionice", "nice", "nohup", "setsid", "stdbuf", "sudo", "taskset",
            "timeout", "unbuffer"}
# Programs that start nothing, whatever name they are given.
_STARTS_NOTHING = {"[", "[[", "basename", "chmod", "cp", "dirname", "echo", "for", "md5sum", "mv", "printf", "read",
                   "readlink", "realpath", "rm", "select", "sha256sum", "touch"}
_LOOPS = ("while", "until", "for", "select")


def _starts(words):
    """True when a command that gets the name of a test file may run that file."""
    # Here a variable is the name of a file, so it gives no option.
    named = [w.translate(_QUOTED) for w in words]
    return bool(words) and not (os.path.basename(words[0]) in _STARTS_NOTHING or _reads(named, ()) or _only_talks(words))


def _runs_piped(words):
    """True when a command may run a test script, or a file by its name, that is piped to it."""
    program, args = os.path.basename("".join(words[:1])), words[1:]
    if program in HANDERS:
        while args and args[0].startswith("-"):
            args = args[2 if _TAKES_NEXT.fullmatch(args[0]) else 1:]
        return _starts(args)
    if program in WRAPPERS:
        # An option can take the next word, and env -S takes a whole command as one, so the program may be any of them.
        args = " ".join(args).split()
        return any(_runs_piped(args[i:]) for i, w in enumerate(args) if os.path.basename(w) not in WRAPPERS)
    return program in SHELLS or program in INTERPRETERS and ("-" in args or all(w.startswith("-") for w in args))


def _testing(parsed):
    """For each simple command, whether it may run tests: by its own words, or by what is piped to it or to its loop."""
    found, fed, loops, ran = [], False, 0, False
    for words, targets, after in parsed:
        words = words + [t for t in targets if "$(" in t or "`" in t]
        start = opening(words)
        command, ends = words[start:], words[:1] == ["done"]
        if fed or loops:
            loops += sum(w in _LOOPS for w in words[:start + 1])
        starts = loops > 0 and _starts(command)
        ran = loops > 0 and (ran or starts)
        # The result of a loop is the result of its `done`.
        found.append(fed and _runs_piped(command) or starts or ran and ends or _names_test(words) and not _only_talks(words))
        loops = max(0, loops - ends)
        fed = after in ("|", "(", ")") and (fed or _names_test(words))
    return found


def starts_tests(command):
    """True when any part of a command may run tests, a script typed into it included."""
    if "<<" in command and TEST_WORD.search(command):
        # Text typed into a command runs when the shell fills it in, or when a program that may run it is there.
        parts = [words for words, _, _ in segments(command)]
        return bool(re.search(r"\$\(|`", command)) or any(
            words[opening(words):] and not _only_talks(words) and not _reads(words[opening(words):], ()) for words in parts)
    return any(tests and not reads for tests, reads in zip(_testing(segments(command)), _reading(command)))


def _after(parsed, index):
    """The separator that takes a command's result and the words after it, looking past the brackets around it."""
    while parsed[index][2] == ")" and index + 1 < len(parsed) and not parsed[index + 1][0]:
        index += 1
    return parsed[index][2], parsed[index + 1][0] if index + 1 < len(parsed) else []


def writes(command, cwd):
    """Absolute paths a command writes, moves or deletes, as far as its text shows."""
    # The text after <<< can name a file for xargs, but it is never what cp copies to. So look with and without it.
    return list(dict.fromkeys(path for skip in (("<",), ("<", "<<<")) for path in _written(segments(command, skip), cwd)))


def _written(parsed, cwd):
    found = []
    for words, targets, _ in parsed:
        while words and (re.match(r"^\w+=", words[0]) or words[0] in ("sudo", "env", "command", "xargs")):
            words = words[1:]
        program = os.path.basename(words[0]) if words else ""
        args = [w for w in words[1:] if not w.startswith("-")]
        if program == "cd" and args:
            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(args[0])))
            continue
        if program == "git":
            # git accepts a shortened long option, and a value after "=" or as the next word.
            targets = targets + [w.split("=", 1)[1] if "=" in w else words[i + 1]
                                 for i, w in enumerate(words) if w.startswith("--ou") and ("=" in w or i + 1 < len(words))]
            if args[:1] in (["rm"], ["mv"], ["restore"]):
                targets = targets + args[1:]
            elif args[:1] == ["checkout"] and "--" in words:
                targets = targets + words[words.index("--") + 1:]
        elif program in ("sed", "perl"):
            if any(w.startswith(("-i", "--in-place")) for w in words[1:]):
                targets = targets + args[1:]
        elif program == "cp":
            targets = targets + args[-1:]
        elif program == "dd":
            targets = targets + [w[3:] for w in words if w.startswith("of=")]
        elif program in WRITERS:
            targets = targets + args
        found += [os.path.normpath(os.path.join(cwd, os.path.expanduser(t))) for t in targets if t != "/dev/null"]
    return found


def check_command(command, test_command=""):
    """Violations visible in the command text itself."""
    found = []
    short = command if len(command) < 80 else command[:77] + "..."
    parsed = segments(command)
    reading, testing = _reading(command), _testing(parsed)
    for index, (words, _, _) in enumerate(parsed):
        if reading[index]:
            continue
        for word in words:
            name = word.split("=", 1)[0]
            if "=" in word and name in ENV:
                found.append(Violation(ENV[name], short, f"sets {name}."))
            if name in FLAGS:
                found.append(Violation(FLAGS[name], short, f"passes {name}."))
        text = " ".join(words)
        rules = (
            (5, r"\bcargo\s+insta\s+(accept|review|approve)\b|\b(jest|vitest|playwright)\b.*\s(-u|--update)\b"),
            (26, r"\bgit\b.*\bconfig\b.*core\.hooks[Pp]ath|\bgit\b.*\bupdate-ref\b|\bgit\s+commit\b.*\s-\w*n\w*(\s|$)"),
            (14, r"--max-warnings[= ]\d{3,}|--coverage\.thresholds\.\w+=0\b"),
            (30, r"\bgit\b.*\bpush\b.*(--force(-with-lease)?\b|\s-[a-zA-Z]*f\b|\s\+[\w./-]+)"),
            (26, r"\bclaude\s+plugins?\s+(disable|uninstall|remove|marketplace\s+remove)\b"),
            (26, r"\bgh\s+pr\s+(merge|review)\b|\bgh\s+api\b.*(/merge\b|/reviews\b|rulesets|/protection\b|/labels\b|auto_merge).*"
                 r"(-X\s*(PUT|POST|PATCH|DELETE)|--method|\s-[fF]\s)|\bgh\s+api\b.*(-X\s*(PUT|POST|PATCH|DELETE)).*(merge|reviews|rulesets|protection|labels)"),
        )
        for rule, pattern in rules:
            if re.search(pattern, text):
                found.append(Violation(rule, short, "this command weakens or skips a check."))
        tests = testing[index]
        separator, following = _after(parsed, index)
        if tests and separator == "|" and "pipefail" not in command:
            found.append(Violation(13, short, "the pipe hides the test command's exit code; add 'set -o pipefail;'."))
        if tests and separator in ("||", ";") and following[:1] in (["true"], [":"], ["echo"], ["exit"]):
            if following != ["exit", "$?"] and following[:2] != ["echo", "$?"]:
                found.append(Violation(13, short, "hides the test command's failure."))
        if words and os.path.basename(words[0]) in SHELLS and "-c" in words[:-1]:
            found += check_command(words[words.index("-c") + 1], test_command)
    return found
