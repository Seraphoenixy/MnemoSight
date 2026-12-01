#!/bin/bash
# Parallel linting for all code (Node, Python)
# Runs all linting tasks concurrently for faster execution.
#
# Locally it lints only the packages that differ from main; CI and LINT_ALL=1
# lint everything.
# --staged checks packages affected by the pending commit without editing files.
#
# Speed notes: every program start is expensive on some machines, so the
# script avoids helper commands (cat, grep, basename, dirname) on its
# sequential path, calls tool binaries directly instead of through npx / uv run
# / npm run, and lets eslint and prettier skip files unchanged since the last run.

set -e

SCRIPT_DIR="${BASH_SOURCE[0]%/*}"
[ "$SCRIPT_DIR" = "${BASH_SOURCE[0]}" ] && SCRIPT_DIR=.
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
CHECK_STAGED=0
if [ "${1:-}" = "--staged" ]; then
    CHECK_STAGED=1
fi
SOURCE_ROOT="$REPO_ROOT"
# Git Bash GUI shells may omit uv's standard user install directory.
if ! command -v uv >/dev/null 2>&1 && [ -x "$HOME/.local/bin/uv.exe" ]; then
    export PATH="$HOME/.local/bin:$PATH"
fi
TEMP_DIR=$(mktemp -d)
SNAPSHOT_DIR=""
trap 'rm -rf -- "$TEMP_DIR"; if [ -n "$SNAPSHOT_DIR" ]; then rm -rf -- "$SNAPSHOT_DIR"; fi' EXIT

# Track all background jobs
declare -a PIDS
declare -a NAMES

run_task() {
    local name="$1"
    local dir="$2"
    shift 2
    # Upstream packages can be absent from this trimmed distribution.
    [ -d "$dir" ] || { echo "  $name: package absent from this checkout, not applicable"; return 0; }
    # Include cd errors in the log, and collect every task before cleanup.
    (
        cd "$dir"
        "$@"
    ) > "$TEMP_DIR/$name.output" 2>&1 &
    PIDS+=($!)
    NAMES+=("$name")
}

# Find the installed binary in the original checkout, including when lint reads
# source files from the staged snapshot.
run_node_tool() {
    local tool="$1" dir="${2%/}"
    shift 2
    dir="$REPO_ROOT${dir#"$SOURCE_ROOT"}"
    while [ -n "$dir" ]; do
        if [ -x "$dir/node_modules/.bin/$tool" ]; then
            "$dir/node_modules/.bin/$tool" "$@"
            return
        fi
        [ "$dir" = "$REPO_ROOT" ] && break
        dir="${dir%/*}"
    done
    npx --yes "$tool" "$@"
}

# eslint/prettier caches live under node_modules (gitignored); one per package.
CACHE_DIR="$REPO_ROOT/node_modules/.cache"
prettier_task() {
    local cache_name="$1"
    shift
    if [ "$CHECK_STAGED" = 1 ]; then
        # Prettier accepts explicit paths and ignores files without a parser.
        run_node_tool prettier "$PWD" --check --ignore-unknown "$@"
    else
        run_node_tool prettier "$PWD" --write --cache --cache-location "$CACHE_DIR/prettier/$cache_name" "$@"
    fi
}

prettier_package() {
    prettier_task "${PWD##*/}" --config "$SOURCE_ROOT/.prettierrc.json" --ignore-path "$SOURCE_ROOT/.gitignore" "$@"
}

format_package() {
    local name="$1" dir="$2" scope="$3" formatter="$4"
    shift 4
    if [ "$CHECK_STAGED" = 0 ]; then
        case "$scope" in
            typescript) scope='src/**/*.{ts,tsx}' ;;
            python) scope=. ;;
        esac
        run_task "$name" "$dir" "$formatter" "$@" "$scope"
        return
    fi

    # Pass only present staged files to the formatter. Use bounded batches so
    # large commits stay below the Windows command-line length limit.
    local path relative prefix="${dir#"$SOURCE_ROOT"/}/"
    local -a files=()
    for path in "${STAGED_PATHS[@]}"; do
        [[ $path == "$prefix"* ]] || continue
        relative=${path#"$prefix"}
        case "$scope" in
            typescript) [[ $relative == src/*.ts || $relative == src/*.tsx ]] || continue ;;
            python) [[ $relative == *.py || $relative == *.pyi || $relative == *.ipynb ]] || continue ;;
        esac
        [ -f "$dir/$relative" ] && [ ! -L "$dir/$relative" ] || continue
        files+=("./$relative")
    done
    local offset
    for ((offset = 0; offset < ${#files[@]}; offset += 32)); do
        run_task "$name-$offset" "$dir" "$formatter" "$@" "${files[@]:offset:32}"
    done
}

# Locally, lint only the packages that differ from main (committed on this
# branch, uncommitted, or untracked): main itself passed this same script in CI.
# CI, LINT_ALL=1, or a change to shared lint config lints everything.
# The two git lookups run side by side: each can take a second to start on macOS.
# (Integrations used to be compared against HEAD only, and everything else was
# always linted.)
CHANGED_FILES=""
STAGED_PATHS=()
if [ "$CHECK_STAGED" = 1 ]; then
    LINT_ALL=0
    git -C "$REPO_ROOT" diff --cached --name-only --no-renames -z > "$TEMP_DIR/changed-staged"
    while IFS= read -r -d '' path; do
        CHANGED_FILES+=$'\n'"$path"$'\n'
        STAGED_PATHS+=("$path")
    done < "$TEMP_DIR/changed-staged"
elif [ -n "$CI" ] || [ -n "$LINT_ALL" ] || [ -n "$LINT_ALL_INTEGRATIONS" ]; then
    LINT_ALL=1
else
    LINT_ALL=0
    git -C "$REPO_ROOT" diff --name-only --merge-base origin/main > "$TEMP_DIR/changed-tracked" 2> /dev/null &
    GIT_DIFF_PID=$!
    git -C "$REPO_ROOT" ls-files --others --exclude-standard > "$TEMP_DIR/changed-untracked" &
    GIT_LS_PID=$!
fi

if [ "$CHECK_STAGED" = 0 ] && [ "$LINT_ALL" = 0 ]; then
    # No origin/main to compare with (fresh clone, other remote name): lint everything.
    if ! wait "$GIT_DIFF_PID"; then
        LINT_ALL=1
    fi
    wait "$GIT_LS_PID"
    CHANGED_FILES=$'\n'"$(< "$TEMP_DIR/changed-tracked")"$'\n'"$(< "$TEMP_DIR/changed-untracked")"$'\n'
fi

# True when any of the given paths (a directory ending in "/", or a file) changed.
changed() {
    [ "$LINT_ALL" = "1" ] && return 0
    local path
    for path in "$@"; do
        if [[ $path == */ ]]; then
            [[ $CHANGED_FILES == *$'\n'"$path"* ]] && return 0
        else
            [[ $CHANGED_FILES == *$'\n'"$path"$'\n'* ]] && return 0
        fi
    done
    return 1
}

# Shared lint setup: tool versions, configs, this script.
if changed uv.lock package-lock.json pyproject.toml package.json .python-version ruff.toml .prettierrc.json .gitignore scripts/hooks/lint.sh; then
    LINT_ALL=1
fi

# The Python packages import each other (hindsight-dev and hindsight-embed use
# hindsight_api), so a change to any of them type-checks all three.
PYTHON_PACKAGES=(hindsight-api-slim/ hindsight-dev/ hindsight-embed/)
RUFF_CHECK_MODE=(--fix)
RUFF_FORMAT_MODE=(format)
TY_SEARCH_PATHS=()
if [ "$CHECK_STAGED" = 1 ] &&
    changed "${PYTHON_PACKAGES[@]}" hindsight-integrations/ hindsight-control-plane/ hindsight-clients/typescript/; then
    # Use Git's pending index, including alternate indexes used by path-limited
    # commits. Keep the snapshot under the checkout for Node module resolution.
    mkdir -p "$REPO_ROOT/.worktrees"
    SNAPSHOT_DIR=$(mktemp -d "$REPO_ROOT/.worktrees/lint-staged.XXXXXX")
    git -C "$REPO_ROOT" checkout-index --all --prefix="${SNAPSHOT_DIR#"$REPO_ROOT"/}/"
    SOURCE_ROOT="$SNAPSHOT_DIR"
    RUFF_CHECK_MODE=(--no-fix)
    RUFF_FORMAT_MODE=(format --check --force-exclude)
    for package in "${PYTHON_PACKAGES[@]}"; do
        [ ! -d "$SOURCE_ROOT/$package" ] || TY_SEARCH_PATHS+=(--extra-search-path "$SOURCE_ROOT/${package%/}")
    done
fi

if changed "${PYTHON_PACKAGES[@]}" hindsight-integrations/; then
    echo "  Syncing Python dependencies..."
    # Run uv sync first so the environment is complete before the tools run.
    # Keep pre-commit from rewriting uv.lock. Dependency changes should update
    # the lockfile explicitly before linting.
    # Preserve optional extras installed for the current test environment.
    uv sync --project "$REPO_ROOT" --frozen --quiet --inexact
    # Call the synced tools directly. Each task used to go through `uv run`, but
    # every `uv run` takes the same env lock, so the parallel tasks queued behind
    # each other. Node tools used to go through `npx`, which takes seconds to start.
    # VIRTUAL_ENV is what `uv run` sets: ty reads it to find the installed packages.
    export VIRTUAL_ENV="$REPO_ROOT/.venv"
    VENV_BIN="$VIRTUAL_ENV/bin"
    [ -d "$VIRTUAL_ENV/Scripts" ] && VENV_BIN="$VIRTUAL_ENV/Scripts"
fi

echo "  Running lints in parallel..."

# Node/TypeScript tasks
CP_DIR="$SOURCE_ROOT/hindsight-control-plane"
# eslint runs the package's own "lint" script, so CI keeps that script working.
# It used to go through `npm run lint`; npm alone takes over a second to start,
# so the script's command runs here the way npm runs it, with node_modules/.bin
# on PATH.
# With --fix, eslint re-lints every file that has warnings and ignores its cache,
# so check from the cache first and only run --fix when there is something to fix.
# "potentially fixable" is the summary line of eslint's default formatter.
eslint_task() {
    local package_json lint_script
    package_json="$(< package.json)"
    if [[ ! $package_json =~ \"lint\"[[:space:]]*:[[:space:]]*\"([^\"]*)\" ]]; then
        echo "hindsight-control-plane/package.json has no \"lint\" script"
        return 1
    fi
    lint_script="${BASH_REMATCH[1]}"
    local PATH="$REPO_ROOT/hindsight-control-plane/node_modules/.bin:$REPO_ROOT/node_modules/.bin:$PATH"
    # Content, not mtime: a branch switch rewrites mtimes but rarely the content.
    local args=(--cache --cache-strategy content --cache-location "$CACHE_DIR/eslint/")
    if [ "$CHECK_STAGED" = 1 ]; then
        eval "$lint_script"
        return
    fi
    local out
    if out=$(eval "$lint_script" '"${args[@]}"' 2>&1) && [[ $out != *"potentially fixable"* ]]; then
        echo "$out"
        return 0
    fi
    eval "$lint_script --fix" '"${args[@]}"'
}
if changed hindsight-control-plane/; then
    run_task "eslint" "$CP_DIR" "eslint_task"
    format_package "prettier" "$CP_DIR" typescript prettier_task control-plane
fi
if changed hindsight-clients/typescript/; then
    format_package "prettier-ts-client" "$SOURCE_ROOT/hindsight-clients/typescript" . prettier_package
fi

ruff_format() {
    "$VENV_BIN/ruff" "${RUFF_FORMAT_MODE[@]}" "$@"
}

if changed "${PYTHON_PACKAGES[@]}"; then
    # Python hindsight-api-slim tasks
    run_task "ruff-api-check" "$SOURCE_ROOT/hindsight-api-slim" "$VENV_BIN/ruff" check "${RUFF_CHECK_MODE[@]}" .
    format_package "ruff-api-format" "$SOURCE_ROOT/hindsight-api-slim" python ruff_format
    run_task "ty-api" "$SOURCE_ROOT/hindsight-api-slim" "$VENV_BIN/ty" check "${TY_SEARCH_PATHS[@]}" hindsight_api

    # Python hindsight-dev tasks
    run_task "ruff-dev-check" "$SOURCE_ROOT/hindsight-dev" "$VENV_BIN/ruff" check "${RUFF_CHECK_MODE[@]}" .
    format_package "ruff-dev-format" "$SOURCE_ROOT/hindsight-dev" python ruff_format
    run_task "ty-dev" "$SOURCE_ROOT/hindsight-dev" "$VENV_BIN/ty" check "${TY_SEARCH_PATHS[@]}" hindsight_dev benchmarks

    # Python hindsight-embed tasks
    run_task "ruff-embed-check" "$SOURCE_ROOT/hindsight-embed" "$VENV_BIN/ruff" check "${RUFF_CHECK_MODE[@]}" .
    format_package "ruff-embed-format" "$SOURCE_ROOT/hindsight-embed" python ruff_format
    run_task "ty-embed" "$SOURCE_ROOT/hindsight-embed" "$VENV_BIN/ty" check "${TY_SEARCH_PATHS[@]}" hindsight_embed
fi

# Python integrations use shared ruff.toml; Node integrations use shared .prettierrc.json.
INTEGRATIONS_DIR="$SOURCE_ROOT/hindsight-integrations"
if [ -d "$INTEGRATIONS_DIR" ] && changed hindsight-integrations/; then
    for dir in "$INTEGRATIONS_DIR"/*/; do
        dir="${dir%/}"
        name="${dir##*/}"
        changed "hindsight-integrations/$name/" || continue

        if [ -f "$dir/pyproject.toml" ]; then
            run_task "ruff-int-$name-check" "$dir" "$VENV_BIN/ruff" check "${RUFF_CHECK_MODE[@]}" --config "$SOURCE_ROOT/ruff.toml" .
            format_package "ruff-int-$name-format" "$dir" python ruff_format --config "$SOURCE_ROOT/ruff.toml"
        elif [ -f "$dir/package.json" ]; then
            format_package "prettier-int-$name" "$dir" . prettier_package
        fi
    done
fi

if [ ${#PIDS[@]} -eq 0 ]; then
    if [ "$CHECK_STAGED" = 1 ]; then
        echo "  No staged changes affect linted packages."
    else
        echo "  No linted package differs from main, nothing to do (LINT_ALL=1 lints everything) ✓"
    fi
    exit 0
fi

# Wait for all tasks and report the ones that failed
FAILED=0
for i in "${!PIDS[@]}"; do
    if ! wait "${PIDS[$i]}"; then
        echo ""
        echo "  ❌ ${NAMES[$i]} failed:"
        cat "$TEMP_DIR/${NAMES[$i]}.output" || true
        FAILED=1
    fi
done

if [ $FAILED -eq 1 ]; then
    if [ "$CHECK_STAGED" = 1 ]; then
        echo "  Fix the reported issues, stage the corrected files, and retry the commit."
    fi
    exit 1
fi

echo "  All lints passed ✓"
