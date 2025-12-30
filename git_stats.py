#!/usr/bin/python3
from __future__ import annotations

import argparse
import collections
import os
import subprocess
import sys
import typing as t_

import termcolor


class GitError(ValueError):
    pass


class ReviewError(GitError):
    pass


def run_git_command(cmd: list[str]) -> str:
    p = subprocess.run([i for i in cmd if i], capture_output=True, text=True, check=False)
    if p.returncode:
        raise GitError(p.stderr.strip("\n"))
    return p.stdout.strip("\n")


def space_print(val: str, max_val: int, left: bool = True) -> str:
    spacing = max_val - len(val)
    if left:
        return f"{val}{' ' * spacing}"
    return f"{' ' * spacing}{val}"


def split_paths(a: str, b: str) -> t_.Tuple[str, str, str]:
    common = os.path.commonpath((a, b))
    return common, os.path.relpath(a, common), os.path.relpath(b, common)


def _unsafe_int(val: str) -> int:
    """
    Attempt to convert the input to an integer. If the input can not be converted return 0
    """
    try:
        return int(val)
    except ValueError:
        return 0


def multi_max(m: t_.Iterable[t_.Iterable[int]]) -> t_.Tuple[int, ...]:
    return tuple(max(i) for i in zip(*m))


Change = collections.namedtuple("Change", ["op", "paths", "total", "plus", "minus"])


class Stats:
    """
    Container class to make funcationality of `git stats` more organized. After
    initializing you probably want to call do_stats()

    Inputs:
        base_ref: ref to start from (well really it starts from the common ref between
            base and head).
        head_ref: the ref to go to. If you don't know what to put here, put "@". That
            means the current commit.
        reverse: Print the most recent commit first instead of last (NOTE: this behavior
            is different than most git commands, but in my opinion much more useful).
        number: Number the commits between base and head (shows <current>/<total>)
        log: Show the log entry for the commit.
        files: Show a compact summary of which files changed and how (new, deleted,
            modified, copied, renamed)
        color: Show color to make output faster to read.
        combined: Output as though <base_ref>..<head_ref> were a single commit. If
            specified, log entries will not be show (regardless of log value)
    """

    def __init__(
        self,
        base_ref: str,
        head_ref: str,
        reverse: bool = False,
        number: bool = True,
        log: bool = True,
        files: bool = True,
        color: bool = True,
        combined: bool = False,
    ):
        self.base_ref = base_ref
        self.head_ref = head_ref
        self.reverse = reverse
        self.number = number
        self.log = log
        self.files = files
        self.color = color
        self.combined = combined

        # Format for a single line of changes
        # op, path, total, plus, minus
        self._mod_fmt = "{op} {path}"
        self._stats_fmt = "{total} {plus} {minus}"
        self._line_fmt = " {mod} | {stats}"

        try:
            self.common_ref = run_git_command(["git", "merge-base", base_ref, head_ref])
        except GitError as e:
            if e.args[0]:
                raise
            raise GitError("No shared History between base and head references") from None

        head_ref_raw = run_git_command(["git", "rev-parse", head_ref])
        current_ref_raw = run_git_command(["git", "rev-parse", "@"])

        self._head_is_current = (head_ref_raw == current_ref_raw)  # pylint: disable=superfluous-parens

    @staticmethod
    def get_modifications(base_ref: str, head_ref: str) -> list[list[str]]:
        return [
            i.split("\t")
            for i in run_git_command(
                ["git", "diff", "--name-status", base_ref, head_ref]
            ).split("\n")
            if i
        ]

    @staticmethod
    def get_stats(base_ref: str, head_ref: str) -> list[list[str]]:
        return [
            i.split("\t")
            for i in run_git_command(["git", "diff", "--numstat", base_ref, head_ref]).split("\n")
            if i
        ]

    @classmethod
    def get_changes(cls, base_ref: str, head_ref: str) -> list[Change]:
        mods = cls.get_modifications(base_ref, head_ref)
        stats = cls.get_stats(base_ref, head_ref)
        # NOTE: I'm assuming `git diff --name-status` and `git diff --numstat` will return the same
        # affected filepaths in the same order
        return [
            Change(
                # pulled from mods
                op=i[0][0],
                paths=i[0][1:],
                # pulled from stats
                total=str(_unsafe_int(i[1][0]) + _unsafe_int(i[1][1])),
                plus=i[1][0],
                minus=i[1][1],
            )
            for i in zip(mods, stats)
        ]

    @staticmethod
    def get_max_lens(changes: list[Change]) -> Change:
        """
        Get the maximum lenghts of each part of change within a list of changes (e.g. longest path,
        logest total (173 is, 10 is 2), etc.)

        Inputs:
            changes: The list of changes
        Returns:
            A Change where each element is an int representing the length of the longest element in
            the list
        """
        return Change(
            *multi_max(
                (
                    1,
                    max(len(str(j)) for j in i.paths),
                    len(str(i.total)),
                    len(str(i.plus)),
                    len(str(i.minus)),
                )
                for i in changes
            )
        )

    def color_str(self, string: str, color: str) -> str:
        """
        Make <string> the color <color> if color is enabled for this Stats instance.
        Inputs:
            string: The string to color.
            color: The color to make the string (termcolor.colred colors)
        Returns:
            <string> but colored if color is enabled, otherwise it returns <string> unmodified
        """

        if not self.color:
            return string
        return termcolor.colored(string, color)

    def _format_stats(self, change: Change, max_lens: Change) -> str:
        """
        Formats the stats portion of the line (total, plus, minus).
        Inputs:
            change: The change to format.
            max_lens: The maximum lengths of all changes (for spacing)
        Returns:
            A formatted string of file stats
        """
        return self._stats_fmt.format(
            total=space_print(change.total, max_lens.total, left=False),
            plus=self.color_str(space_print(change.plus, max_lens.plus, left=False), "green"),
            minus=self.color_str(space_print(change.minus, max_lens.minus, left=False), "red"),
        )

    def _format_rename(self, change: Change, max_lens: Change) -> tuple[str, str]:
        """
        Formats a git rename change.
        Inputs:
            change: The change to operate on
            max_lens: The maximum lengths of all changes (for spacing)
        Returns:
            A Tuple containing the two formatted lines
        """
        # Make paths
        if self.color:
            common, old_path, new_path = split_paths(change.paths[0], change.paths[1])
            old_path_fmt = os.path.join(common, self.color_str(old_path, "magenta"))
            new_path_fmt = os.path.join(common, self.color_str(new_path, "cyan"))
        else:
            old_path_fmt = change.paths[0]
            new_path_fmt = change.paths[1]

        # Add spacing -- We can't use space_print here because coloring the string changes its
        # length, so we have to calculate the length off of change.paths rather than path_fmt
        old_path_fmt += " " * (max_lens.paths - len(change.paths[0]))
        new_path_fmt += " " * (max_lens.paths - len(change.paths[1]))

        return (
            self._line_fmt.format(
                mod=self._mod_fmt.format(
                    op=self.color_str(change.op, "magenta"), path=old_path_fmt
                ),
                stats=self._format_stats(change, max_lens),
            ),
            # The second line of rename doesn't show stats
            " {}".format(self._mod_fmt.format(op=self.color_str(">", "cyan"), path=new_path_fmt))
        )

    def _format_copy(self, change: Change, max_lens: Change) -> tuple[str, str]:
        """
        Formats a git copy change
        Inputs:
            change: The change to operate on
            max_lens: the maximum lenths of all changes (for spacing)
        Returns:
            A Tuple containing the two formatted lines
        """
        if self.color:
            common, _, new_path = split_paths(change.paths[0], change.paths[1])
            new_path_fmt = os.path.join(common, self.color_str(new_path, "green"))
        else:
            new_path_fmt = change.paths[1]

        # Old path isn't colored for copy
        old_path_fmt = space_print(change.paths[0], max_lens.paths)

        # Add spacing
        new_path_fmt += " " * (max_lens.paths - len(change.paths[1]))

        return (
            self._line_fmt.format(
                mod=self._mod_fmt.format(op=change.op, path=old_path_fmt),
                stats=self._format_stats(change, max_lens),
            ),
            # The second line of copy doesn't show stats
            " {}".format(self._mod_fmt.format(op=self.color_str("+", "green"), path=new_path_fmt)),
        )

    def _format_simple(self, change: Change, max_lens: Change, color: str) -> tuple[str]:
        return (
            self._line_fmt.format(
                mod=self._mod_fmt.format(
                    op=self.color_str(change.op, color),
                    path=self.color_str(space_print(change.paths[0], max_lens.paths), color),
                ),
                stats=self._format_stats(change, max_lens),
            ),
        )

    def _format_add(self, change: Change, max_lens: Change) -> tuple[str]:
        """
        Formats a git add change
        Inputs:
            change: The change to operate on
            max_lens: The maximum lengths of all changes (for spacing)
        Returns:
            A tuple contianing the one formatted line
        """
        return self._format_simple(change, max_lens, "green")

    def _format_del(self, change: Change, max_lens: Change) -> tuple[str]:
        """
        Formats a git delete change
        Inputs:
            change: The change to operate on
            max_lens: The maximum lengths of all changes (for spacing)
        Returns:
            A tuple containing the one formatted line
        """
        return self._format_simple(change, max_lens, "red")

    def _format_modify(self, change: Change, max_lens: Change) -> tuple[str]:
        """
        Formats a git modify change
        Inputs:
            change: The change to operate on
            max_lens: The maximum lengths of all changes (for spacing)
        Returns:
            A tuple containing the one formatted line
        """
        return self._format_simple(change, max_lens, "yellow")

    def condensed_stat(self, head_ref: str, base_ref: t_.Optional[str] = None) -> t_.Iterator[str]:
        """
        This function contains the logic behind the files output of git stats. This function spits
        out information about file modifications in a concise but complete manner. It's kind of like
        git status but for changes that have already been committed. It reports the type of
        modification (add, delete, modify, rename, copy), the file or files for rename/copy that
        were modified, the total lines changed, the lines added, and the lines removed. This
        functionality is why this script written. Because this is doing something git does
        (directly), all of the formatting (including colors) is done here.

        Inputs:
            head_ref: The commit to go to
            base_ref: The commit to start from. Defaults to <head_ref>~1
        Returns:
            An iterator for each line of output
        """
        if base_ref is None:
            # Set base to commit before head_ref
            base_ref_str = f"{head_ref}~1"
        else:
            base_ref_str = base_ref

        changes = self.get_changes(base_ref_str, head_ref)
        if not changes:
            # Nothing to do
            return

        max_lens = self.get_max_lens(changes)

        # Everybody loves dispatch tables
        dispatch_table = {
            "R": self._format_rename,
            "C": self._format_copy,
            "A": self._format_add,
            "D": self._format_del,
            "M": self._format_modify,
        }

        for i in changes:
            # Truncate op
            if len(i.op) > 1:
                change = Change(i.op[0], *i[1:])
            else:
                change = i

            try:
                func = dispatch_table[change.op]
            except KeyError:
                raise ValueError(f"Unknown op '{change.op}'") from None

            yield from func(change, max_lens)

        summary = run_git_command(["git", "diff", "--shortstat", base_ref_str, head_ref])
        yield summary

    def do_combined_stats(self) -> t_.Iterator[str]:
        """
        Show all the modifications that happened from common(base, head)..head combined, instead of
        broken down commit by commit. Not compatible with log
        """
        if self.number:
            num_commits = len(
                run_git_command(
                    [
                        "git",
                        "rev-list",
                        "--ancestry-path",
                        f"{self.common_ref}..{self.head_ref}",
                    ]
                ).split("\n")
            )
            header = "{} {} {}".format(
                self.color_str("Combined", "yellow"),
                self.color_str(str(num_commits), "cyan"),
                self.color_str("commits", "yellow"),
            )
            if self._head_is_current:
                if self.get_modifications("@", ""):
                    header += self.color_str(" + uncommitted changes", "yellow")
            header += self.color_str(":", "yellow")
            yield header
        yield from self.condensed_stat(self.head_ref, base_ref=self.common_ref)

    @staticmethod
    def get_commits(base_ref: str, head_ref: str, reverse: bool = False) -> list[str]:
        """
        Get the commit hashes between common(base, head)..head
        Inputs:
            base_ref: The commit to start from
            head_ref: The commit to go until
            reverse: Print head first instead of common(base, head) first. NOTE: This differes from
                how most of the other git command do reverse (for some reason they want most recent
                at the top by default)
        Return: List of commit hashes
        """
        if reverse:
            commits = run_git_command(
                [
                    "git",
                    "rev-list",
                    "--ancestry-path",
                    f"{base_ref}..{head_ref}",
                ]
            ).split("\n")
        else:
            commits = run_git_command(
                [
                    "git",
                    "rev-list",
                    "--ancestry-path",
                    "--reverse",
                    f"{base_ref}..{head_ref}",
                ]
            ).split("\n")
        # Remove any empty entries
        return [i for i in commits if i]

    def do_stats(self) -> t_.Iterator[str]:
        """
        Perform `git stats`. You can think of this as the main for Stats. By default goes through
        each commit between common(base, head)..head and prints the log for the commit, and a
        compact summary of the file changes (not diffs use `git show --reverse base..head` for that)
        """
        if self.combined:
            yield from self.do_combined_stats()
            return

        commits = self.get_commits(self.common_ref, self.head_ref, reverse=self.reverse)
        if not commits:
            return

        for i, commit in enumerate(commits):
            header = ""
            if self.number:
                header += self.color_str(f"{i + 1}/{len(commits)} ", "cyan")
            footer = ""
            if self.number:
                if self.reverse:
                    relative = i + 1
                else:
                    relative = len(commits) - i
                footer += self.color_str(f" [~{relative}]", "cyan")

            if self.log:
                if self.color:
                    log_output = run_git_command(
                        ["git", "log", "--color", f"{commit}~1..{commit}"]
                    ).split("\n")
                else:
                    log_output = run_git_command(
                        ["git", "log", "--no-color", f"{commit}~1..{commit}"]
                    ).split("\n")
                log_it = iter(log_output)

                # Combine header with log output and yield all log output
                try:
                    first_log_line = next(log_it)
                except StopIteration:
                    # Should never happen -- if there are commits then git log should have output,
                    # and we've already verified that there are commits
                    first_log_line = ""
                yield f"{header}{first_log_line}{footer}"
                yield from log_it

            else:
                commit_str = self.color_str(f"commit {commit}", "yellow")
                yield f"{header}{commit_str}{footer}"

            if self.files:
                if self.log:
                    yield ""
                yield from self.condensed_stat(commit)

            if len(commits) > 1 and i < len(commits) - 1:
                if self.log:
                    # Double space between subsequent log entries
                    yield ""
                    yield ""
                elif self.files:
                    yield ""

        # Uncommitted changes
        if self._head_is_current:
            if self.files:
                dirty_state_results = self.condensed_stat("", base_ref="@")
                # Check if condensed_stat produced anything
                try:
                    first_result = next(dirty_state_results)
                except StopIteration:
                    first_result = None

                if first_result:
                    if len(commits):
                        if self.log:
                            yield ""
                            yield ""
                        elif self.files:
                            yield ""
                    yield "Uncommitted Changes"
                    if self.log:
                        yield ""
                    yield first_result
                    yield from dirty_state_results


def main(argv: t_.Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--no-log",
        action="store_false",
        dest="log",
        help="Don't show commit log",
    )
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="Show most recent commits first. This is backwards from `git log`",
    )
    parser.add_argument(
        *("-c", "--combined"),
        action="store_true",
        help="Show aggregate results instead of per commit. Also sets --no-log",
    )
    parser.add_argument(
        "--no-files",
        action="store_false",
        dest="files",
        help="Don't show color on output",
    )
    parser.add_argument(
        "--no-color",
        action="store_false",
        dest="color",
        help="Don't show color on output",
    )
    parser.add_argument(
        "--no-number",
        action="store_false",
        dest="number",
        help="Don't show \"x/y\" before every commit entry",
    )
    parser.add_argument(
        "base_ref",
        action="store",
        default="@~1",
        nargs="?",
        help="The starting reference",
    )
    parser.add_argument(
        "head_ref",
        action="store",
        default="@",
        nargs="?",
        help="The ending reference",
    )

    if argv is None:
        args = parser.parse_args()
    else:
        args = parser.parse_args(argv)

    try:
        s = Stats(
            args.base_ref,
            args.head_ref,
            reverse=args.reverse,
            number=args.number,
            log=(args.log and (not args.combined)),
            files=args.files,
            color=args.color,
            combined=args.combined,
        )
        for line in s.do_stats():
            print(line)
    except GitError as e:
        print(e, file=sys.stderr)


if __name__ == "__main__":
    main()
