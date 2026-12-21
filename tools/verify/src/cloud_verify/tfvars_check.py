"""Strict HCL2 .tfvars parser and environment profile verification."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import ValidationError

from cloud_verify.models import (
    CheckResult,
    CheckStatus,
    EnvironmentTfvars,
    ProfileName,
    VerificationReport,
)

type HclValue = str | int | float | bool | list[HclValue] | dict[str, HclValue] | None

ECR_PUBLIC_WP_IMAGE_RE = re.compile(
    r"^public\.ecr\.aws/docker/library/wordpress:[0-9]+\.[0-9]+\.[0-9]+-php[0-9]+\.[0-9]+-apache$"
)
DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


class HclParseError(ValueError):
    """Raised when an HCL .tfvars file contains invalid syntax or duplicate keys."""


class _TokenKind(StrEnum):
    IDENT = "IDENT"
    STRING = "STRING"
    NUMBER = "NUMBER"
    EQUALS = "EQUALS"
    COLON = "COLON"
    COMMA = "COMMA"
    LBRACKET = "LBRACKET"
    RBRACKET = "RBRACKET"
    LBRACE = "LBRACE"
    RBRACE = "RBRACE"
    NEWLINE = "NEWLINE"
    EOF = "EOF"


@dataclass(frozen=True)
class _Token:
    kind: _TokenKind
    value: str
    line: int
    column: int


class _HclLexer:
    """Line-and-column tracking lexer for HCL2 .tfvars assignments."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._length = len(text)
        self._pos = 0
        self._line = 1
        self._col = 1

    def tokenize(self) -> list[_Token]:
        tokens: list[_Token] = []
        while self._pos < self._length:
            ch = self._peek()

            if ch in (" ", "\t", "\r"):
                self._advance()
                continue

            if ch == "\n":
                line, col = self._line, self._col
                self._advance()
                tokens.append(_Token(_TokenKind.NEWLINE, "\n", line, col))
                continue

            if ch == "#":
                self._skip_line_comment()
                continue

            if ch == "/" and self._peek(1) == "/":
                self._skip_line_comment()
                continue

            if ch == "/" and self._peek(1) == "*":
                self._skip_block_comment()
                continue

            if ch == "<" and self._peek(1) == "<":
                tokens.append(self._read_heredoc())
                continue

            if ch == '"':
                tokens.append(self._read_string())
                continue

            single_char_map: dict[str, _TokenKind] = {
                "=": _TokenKind.EQUALS,
                ":": _TokenKind.COLON,
                ",": _TokenKind.COMMA,
                "[": _TokenKind.LBRACKET,
                "]": _TokenKind.RBRACKET,
                "{": _TokenKind.LBRACE,
                "}": _TokenKind.RBRACE,
            }
            if ch in single_char_map:
                line, col = self._line, self._col
                self._advance()
                tokens.append(_Token(single_char_map[ch], ch, line, col))
                continue

            if ch == "-" or ch.isdigit():
                tokens.append(self._read_number())
                continue

            if ch.isalpha() or ch == "_":
                tokens.append(self._read_ident())
                continue

            msg = f"Unexpected character {ch!r} at line {self._line}, column {self._col}"
            raise HclParseError(msg)

        tokens.append(_Token(_TokenKind.EOF, "", self._line, self._col))
        return tokens

    def _peek(self, offset: int = 0) -> str:
        idx = self._pos + offset
        if idx >= self._length:
            return ""
        return self._text[idx]

    def _advance(self) -> str:
        ch = self._text[self._pos]
        self._pos += 1
        if ch == "\n":
            self._line += 1
            self._col = 1
        else:
            self._col += 1
        return ch

    def _skip_line_comment(self) -> None:
        while self._pos < self._length and self._peek() != "\n":
            self._advance()

    def _skip_block_comment(self) -> None:
        start_line, start_col = self._line, self._col
        self._advance()
        self._advance()
        while self._pos < self._length:
            if self._peek() == "*" and self._peek(1) == "/":
                self._advance()
                self._advance()
                return
            self._advance()
        msg = f"Unterminated block comment starting at line {start_line}, column {start_col}"
        raise HclParseError(msg)

    def _read_string(self) -> _Token:
        start_line, start_col = self._line, self._col
        self._advance()  # opening quote
        chars: list[str] = []
        escapes: dict[str, str] = {
            '"': '"',
            "\\": "\\",
            "n": "\n",
            "r": "\r",
            "t": "\t",
        }
        while self._pos < self._length:
            ch = self._advance()
            if ch == '"':
                return _Token(_TokenKind.STRING, "".join(chars), start_line, start_col)
            if ch == "\n":
                msg = f"Unterminated string literal at line {start_line}, column {start_col}"
                raise HclParseError(msg)
            if ch == "\\":
                if self._pos >= self._length:
                    msg = f"Incomplete escape sequence at line {self._line}, column {self._col}"
                    raise HclParseError(msg)
                esc = self._advance()
                if esc in escapes:
                    chars.append(escapes[esc])
                elif esc == "u":
                    chars.append(self._read_unicode_escape(4))
                elif esc == "U":
                    chars.append(self._read_unicode_escape(8))
                else:
                    msg = f"Invalid escape \\{esc} at line {self._line}, column {self._col}"
                    raise HclParseError(msg)
            else:
                chars.append(ch)
        msg = f"Unterminated string literal at line {start_line}, column {start_col}"
        raise HclParseError(msg)

    def _read_unicode_escape(self, width: int) -> str:
        hex_digits: list[str] = []
        for _ in range(width):
            if self._pos >= self._length:
                msg = f"Incomplete unicode escape at line {self._line}, column {self._col}"
                raise HclParseError(msg)
            hex_digits.append(self._advance())
        codepoint = int("".join(hex_digits), 16)
        return chr(codepoint)

    def _read_heredoc(self) -> _Token:
        start_line, start_col = self._line, self._col
        self._advance()
        self._advance()
        indented = False
        if self._peek() == "-":
            indented = True
            self._advance()

        marker_chars: list[str] = []
        while self._pos < self._length and (self._peek().isalnum() or self._peek() in ("_", "-")):
            marker_chars.append(self._advance())
        marker = "".join(marker_chars)
        if not marker:
            msg = f"Empty heredoc marker at line {start_line}, column {start_col}"
            raise HclParseError(msg)

        while self._pos < self._length and self._peek() in (" ", "\t", "\r"):
            self._advance()
        if self._peek() != "\n":
            msg = f"Expected newline after heredoc marker {marker!r} at line {self._line}"
            raise HclParseError(msg)
        self._advance()

        lines: list[str] = []
        while self._pos < self._length:
            line_chars: list[str] = []
            while self._pos < self._length and self._peek() != "\n":
                line_chars.append(self._advance())
            if self._pos < self._length and self._peek() == "\n":
                self._advance()
            raw_line = "".join(line_chars).rstrip("\r")
            candidate = raw_line.strip() if indented else raw_line
            if candidate == marker:
                content = "\n".join(lines)
                if indented and lines:
                    non_empty = [ln for ln in lines if ln.strip()]
                    if non_empty:
                        min_indent = min(len(ln) - len(ln.lstrip(" \t")) for ln in non_empty)
                        content = "\n".join(ln[min_indent:] if ln.strip() else "" for ln in lines)
                return _Token(_TokenKind.STRING, content, start_line, start_col)
            lines.append(raw_line)

        msg = f"Unterminated heredoc {marker!r} starting at line {start_line}, column {start_col}"
        raise HclParseError(msg)

    def _read_number(self) -> _Token:
        start_line, start_col = self._line, self._col
        chars: list[str] = []
        if self._peek() == "-":
            chars.append(self._advance())
        has_dot = False
        while self._pos < self._length:
            ch = self._peek()
            if ch.isdigit():
                chars.append(self._advance())
            elif ch == "." and not has_dot:
                has_dot = True
                chars.append(self._advance())
            else:
                break
        raw = "".join(chars)
        if raw in ("-", ".", "-."):
            msg = f"Invalid number {raw!r} at line {start_line}, column {start_col}"
            raise HclParseError(msg)
        return _Token(_TokenKind.NUMBER, raw, start_line, start_col)

    def _read_ident(self) -> _Token:
        start_line, start_col = self._line, self._col
        chars: list[str] = []
        while self._pos < self._length and (
            self._peek().isalnum() or self._peek() in ("_", "-")
        ):
            chars.append(self._advance())
        return _Token(_TokenKind.IDENT, "".join(chars), start_line, start_col)


class _HclParser:
    """Recursive-descent parser for HCL2 .tfvars documents."""

    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._pos = 0

    def parse_document(self) -> dict[str, HclValue]:
        result: dict[str, HclValue] = {}
        self._skip_newlines()
        while self._current().kind != _TokenKind.EOF:
            key_tok = self._expect(_TokenKind.IDENT)
            if key_tok.value in result:
                msg = f"Duplicate key {key_tok.value!r} at line {key_tok.line}, column {key_tok.column}"
                raise HclParseError(msg)
            self._expect(_TokenKind.EQUALS)
            value = self._parse_value()
            result[key_tok.value] = value
            if self._current().kind not in (_TokenKind.NEWLINE, _TokenKind.EOF):
                tok = self._current()
                msg = (
                    f"Expected newline or EOF after assignment to {key_tok.value!r}, "
                    f"got {tok.kind.value} at line {tok.line}, column {tok.column}"
                )
                raise HclParseError(msg)
            self._skip_newlines()
        return result

    def _current(self) -> _Token:
        return self._tokens[self._pos]

    def _advance(self) -> _Token:
        tok = self._tokens[self._pos]
        self._pos += 1
        return tok

    def _skip_newlines(self) -> None:
        while self._current().kind == _TokenKind.NEWLINE:
            self._advance()

    def _expect(self, kind: _TokenKind) -> _Token:
        tok = self._current()
        if tok.kind != kind:
            msg = (
                f"Expected {kind.value}, got {tok.kind.value} ({tok.value!r}) "
                f"at line {tok.line}, column {tok.column}"
            )
            raise HclParseError(msg)
        return self._advance()

    def _parse_value(self) -> HclValue:
        tok = self._current()
        if tok.kind == _TokenKind.STRING:
            self._advance()
            return tok.value
        if tok.kind == _TokenKind.NUMBER:
            self._advance()
            return float(tok.value) if "." in tok.value else int(tok.value)
        if tok.kind == _TokenKind.IDENT:
            self._advance()
            if tok.value == "true":
                return True
            if tok.value == "false":
                return False
            if tok.value == "null":
                return None
            msg = f"Unsupported bare identifier {tok.value!r} at line {tok.line}, column {tok.column}"
            raise HclParseError(msg)
        if tok.kind == _TokenKind.LBRACKET:
            return self._parse_list()
        if tok.kind == _TokenKind.LBRACE:
            return self._parse_object()
        msg = f"Expected value, got {tok.kind.value} at line {tok.line}, column {tok.column}"
        raise HclParseError(msg)

    def _parse_list(self) -> list[HclValue]:
        self._expect(_TokenKind.LBRACKET)
        items: list[HclValue] = []
        self._skip_newlines()
        while self._current().kind != _TokenKind.RBRACKET:
            items.append(self._parse_value())
            self._skip_newlines()
            if self._current().kind == _TokenKind.COMMA:
                self._advance()
                self._skip_newlines()
            elif self._current().kind != _TokenKind.RBRACKET:
                tok = self._current()
                msg = (
                    f"Expected ',' or ']' in list, got {tok.kind.value} "
                    f"at line {tok.line}, column {tok.column}"
                )
                raise HclParseError(msg)
        self._expect(_TokenKind.RBRACKET)
        return items

    def _parse_object(self) -> dict[str, HclValue]:
        self._expect(_TokenKind.LBRACE)
        mapping: dict[str, HclValue] = {}
        self._skip_newlines()
        while self._current().kind != _TokenKind.RBRACE:
            key_tok = self._current()
            if key_tok.kind not in (_TokenKind.IDENT, _TokenKind.STRING):
                msg = (
                    f"Expected object key, got {key_tok.kind.value} "
                    f"at line {key_tok.line}, column {key_tok.column}"
                )
                raise HclParseError(msg)
            self._advance()
            if key_tok.value in mapping:
                msg = (
                    f"Duplicate object key {key_tok.value!r} "
                    f"at line {key_tok.line}, column {key_tok.column}"
                )
                raise HclParseError(msg)
            sep = self._current()
            if sep.kind not in (_TokenKind.EQUALS, _TokenKind.COLON):
                msg = f"Expected '=' or ':' after object key {key_tok.value!r} at line {sep.line}"
                raise HclParseError(msg)
            self._advance()
            mapping[key_tok.value] = self._parse_value()
            if self._current().kind == _TokenKind.COMMA:
                self._advance()
                self._skip_newlines()
            elif self._current().kind == _TokenKind.NEWLINE:
                self._skip_newlines()
            elif self._current().kind != _TokenKind.RBRACE:
                tok = self._current()
                msg = (
                    f"Expected ',', newline, or '}}' in object, got {tok.kind.value} "
                    f"at line {tok.line}, column {tok.column}"
                )
                raise HclParseError(msg)
        self._expect(_TokenKind.RBRACE)
        return mapping


def parse_tfvars_text(text: str) -> dict[str, HclValue]:
    """Parse HCL2 .tfvars text into a strictly typed dictionary."""
    tokens = _HclLexer(text).tokenize()
    return _HclParser(tokens).parse_document()


def parse_tfvars_file(path: Path) -> dict[str, HclValue]:
    """Read and parse an HCL2 .tfvars file from disk."""
    content = path.read_text(encoding="utf-8")
    return parse_tfvars_text(content)


def _check_network_cidrs(tfvars: EnvironmentTfvars, profile: ProfileName) -> CheckResult:
    check_id = f"tfvars.{profile.value}.cidrs"
    title = f"[{profile.value}] Valid non-overlapping VPC and tier subnet CIDRs"
    errors: list[str] = []

    try:
        vpc_net = ipaddress.IPv4Network(tfvars.vpc_cidr, strict=True)
    except ValueError as exc:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message=f"Invalid vpc_cidr {tfvars.vpc_cidr!r}: {exc}",
        )

    if len(tfvars.azs) < 2:
        errors.append(f"azs must specify at least 2 Availability Zones, got {tfvars.azs!r}")
    if len(set(tfvars.azs)) != len(tfvars.azs):
        errors.append(f"azs contains duplicates: {tfvars.azs!r}")
    for az in tfvars.azs:
        if not az.startswith(tfvars.aws_region):
            errors.append(f"AZ {az!r} does not match aws_region {tfvars.aws_region!r}")

    tiers: list[tuple[str, list[str]]] = [
        ("public_subnet_cidrs", tfvars.public_subnet_cidrs),
        ("app_subnet_cidrs", tfvars.app_subnet_cidrs),
        ("db_subnet_cidrs", tfvars.db_subnet_cidrs),
    ]
    parsed_subnets: list[tuple[str, ipaddress.IPv4Network]] = []

    for tier_name, cidr_list in tiers:
        if len(cidr_list) != len(tfvars.azs):
            errors.append(
                f"{tier_name} count ({len(cidr_list)}) does not match azs count ({len(tfvars.azs)})"
            )
        for cidr in cidr_list:
            try:
                subnet = ipaddress.IPv4Network(cidr, strict=True)
            except ValueError as exc:
                errors.append(f"Invalid CIDR {cidr!r} in {tier_name}: {exc}")
                continue
            if not subnet.subnet_of(vpc_net):
                errors.append(f"{tier_name} subnet {cidr} is outside vpc_cidr {tfvars.vpc_cidr}")
            parsed_subnets.append((f"{tier_name}:{cidr}", subnet))

    for i, (label_a, net_a) in enumerate(parsed_subnets):
        for label_b, net_b in parsed_subnets[i + 1 :]:
            if net_a.overlaps(net_b):
                errors.append(f"Overlapping subnets detected: {label_a} overlaps {label_b}")

    if not DOMAIN_RE.match(tfvars.domain_name.lower()):
        errors.append(f"domain_name {tfvars.domain_name!r} is not a valid DNS hostname")

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"vpc_cidr": tfvars.vpc_cidr, "errors": errors},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message=(
            f"VPC {tfvars.vpc_cidr} cleanly contains {len(parsed_subnets)} non-overlapping "
            f"subnets across {len(tfvars.azs)} AZs in {tfvars.aws_region}"
        ),
        details={"vpc_cidr": tfvars.vpc_cidr, "azs": tfvars.azs},
    )


def _check_wordpress_image(tfvars: EnvironmentTfvars, profile: ProfileName) -> CheckResult:
    check_id = f"tfvars.{profile.value}.wordpress_image"
    title = f"[{profile.value}] WordPress image pinned to ECR Public version tag"
    if ECR_PUBLIC_WP_IMAGE_RE.match(tfvars.wordpress_image):
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.PASS,
            message=f"Pinned ECR Public image verified: {tfvars.wordpress_image}",
            details={"wordpress_image": tfvars.wordpress_image},
        )
    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.FAIL,
        message=(
            f"wordpress_image {tfvars.wordpress_image!r} must be pinned to "
            "public.ecr.aws/docker/library/wordpress:<major>.<minor>.<patch>-php<major>.<minor>-apache"
        ),
        details={"wordpress_image": tfvars.wordpress_image},
    )


def verify_tfvars_profile(path: Path, profile: ProfileName) -> list[CheckResult]:
    """Validate a single .tfvars file against its expected demo or prod profile."""
    schema_id = f"tfvars.{profile.value}.schema"
    schema_title = f"[{profile.value}] HCL parse and EnvironmentTfvars schema contract"

    try:
        raw = parse_tfvars_file(path)
    except (OSError, HclParseError) as exc:
        return [
            CheckResult(
                check_id=schema_id,
                title=schema_title,
                status=CheckStatus.FAIL,
                message=f"Failed to parse {path}: {exc}",
            )
        ]

    try:
        tfvars = EnvironmentTfvars.model_validate(raw)
    except ValidationError as exc:
        return [
            CheckResult(
                check_id=schema_id,
                title=schema_title,
                status=CheckStatus.FAIL,
                message=f"EnvironmentTfvars validation failed for {path}: {exc.error_count()} errors",
                details={"errors": [err["msg"] for err in exc.errors()]},
            )
        ]

    is_prod = profile == ProfileName.PROD
    expected_alb_dp = is_prod
    expected_db_dp = is_prod
    expected_skip_snapshot = not is_prod

    results: list[CheckResult] = [
        CheckResult(
            check_id=schema_id,
            title=schema_title,
            status=CheckStatus.PASS,
            message=f"Parsed and validated all 14 root variables from {path.name}",
        ),
        CheckResult(
            check_id=f"tfvars.{profile.value}.environment",
            title=f"[{profile.value}] environment matches profile",
            status=CheckStatus.PASS if tfvars.environment == profile.value else CheckStatus.FAIL,
            message=(
                f"environment == {tfvars.environment!r}"
                if tfvars.environment == profile.value
                else f"Expected environment == {profile.value!r}, got {tfvars.environment!r}"
            ),
            details={"expected": profile.value, "actual": tfvars.environment},
        ),
        CheckResult(
            check_id=f"tfvars.{profile.value}.alb_deletion_protection",
            title=f"[{profile.value}] alb_deletion_protection matches profile",
            status=(
                CheckStatus.PASS
                if tfvars.alb_deletion_protection is expected_alb_dp
                else CheckStatus.FAIL
            ),
            message=(
                f"alb_deletion_protection == {tfvars.alb_deletion_protection}"
                if tfvars.alb_deletion_protection is expected_alb_dp
                else (
                    f"Expected alb_deletion_protection == {expected_alb_dp}, "
                    f"got {tfvars.alb_deletion_protection}"
                )
            ),
            details={"expected": expected_alb_dp, "actual": tfvars.alb_deletion_protection},
        ),
        CheckResult(
            check_id=f"tfvars.{profile.value}.db_deletion_protection",
            title=f"[{profile.value}] db_deletion_protection matches profile",
            status=(
                CheckStatus.PASS
                if tfvars.db_deletion_protection is expected_db_dp
                else CheckStatus.FAIL
            ),
            message=(
                f"db_deletion_protection == {tfvars.db_deletion_protection}"
                if tfvars.db_deletion_protection is expected_db_dp
                else (
                    f"Expected db_deletion_protection == {expected_db_dp}, "
                    f"got {tfvars.db_deletion_protection}"
                )
            ),
            details={"expected": expected_db_dp, "actual": tfvars.db_deletion_protection},
        ),
        CheckResult(
            check_id=f"tfvars.{profile.value}.db_skip_final_snapshot",
            title=f"[{profile.value}] db_skip_final_snapshot matches profile",
            status=(
                CheckStatus.PASS
                if tfvars.db_skip_final_snapshot is expected_skip_snapshot
                else CheckStatus.FAIL
            ),
            message=(
                f"db_skip_final_snapshot == {tfvars.db_skip_final_snapshot}"
                if tfvars.db_skip_final_snapshot is expected_skip_snapshot
                else (
                    f"Expected db_skip_final_snapshot == {expected_skip_snapshot}, "
                    f"got {tfvars.db_skip_final_snapshot}"
                )
            ),
            details={"expected": expected_skip_snapshot, "actual": tfvars.db_skip_final_snapshot},
        ),
        _check_network_cidrs(tfvars, profile),
        _check_wordpress_image(tfvars, profile),
    ]
    return results


def check_tfvars_pair(*, demo_path: Path, prod_path: Path) -> VerificationReport:
    """Verify both demo and prod .tfvars files and aggregate results."""
    checks: list[CheckResult] = []
    checks.extend(verify_tfvars_profile(demo_path, ProfileName.DEMO))
    checks.extend(verify_tfvars_profile(prod_path, ProfileName.PROD))
    return VerificationReport(suite="check-tfvars", checks=checks)
