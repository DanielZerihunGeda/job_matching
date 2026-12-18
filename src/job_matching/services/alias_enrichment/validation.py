"""Validation gate for LLM-proposed alias candidates (catalog-side, domain-scoped)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from job_matching.services.aliases import AliasCatalog, AliasDomain, AliasEntry, canonical_key, normalize_text
from job_matching.services.normalization import normalize_text as normalize_text_func


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Result of validating a single proposed alias."""
    proposed_alias: str
    normalized_alias: str
    status: str  # "accepted", "rejected", "needs_human_review"
    reason: str
    canonical_key: str | None = None


@dataclass(frozen=True, slots=True)
class EntityValidationReport:
    """Validation report for all proposed aliases of a single canonical entity."""
    domain: AliasDomain
    canonical_key: str
    canonical_display: str
    existing_aliases: list[str]
    proposed_aliases: list[str]
    results: list[ValidationResult]


@dataclass(frozen=True, slots=True)
class DomainValidationReport:
    """Aggregated validation report for a domain."""
    domain: AliasDomain
    entity_reports: list[EntityValidationReport]
    summary: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        accepted = sum(1 for er in self.entity_reports for r in er.results if r.status == "accepted")
        rejected = sum(1 for er in self.entity_reports for r in er.results if r.status == "rejected")
        needs_review = sum(1 for er in self.entity_reports for r in er.results if r.status == "needs_human_review")
        object.__setattr__(self, "summary", {
            "accepted": accepted,
            "rejected": rejected,
            "needs_human_review": needs_review,
            "total": accepted + rejected + needs_review,
        })


# Denylist of overly generic terms that should not be accepted as aliases
# These are terms that are too broad/ambiguous to be useful as unique aliases
GENERIC_DENYLIST: set[str] = {
    # Single letters (too ambiguous)
    "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "s", "t", "u", "v", "w", "x", "y", "z",
    # Common abbreviations/acronyms that are too generic
    "ai", "ml", "dl", "ui", "ux", "api", "sdk", "cli", "gui", "tui",
    "db", "sql", "nosql", "ci", "cd", "cicd", "devops", "secops",
    "qa", "qa", "dev", "prod", "stag", "test", "stage", "beta", "alpha",
    "v1", "v2", "v3", "v4", "v5", "ver", "version",
    "app", "web", "mobile", "desktop", "server", "client",
    "lib", "pkg", "mod", "util", "helper", "common", "base", "core",
    "main", "root", "index", "init", "config", "setup", "build", "run",
    "get", "set", "add", "del", "remove", "update", "create", "delete",
    "new", "old", "temp", "tmp", "cache", "log", "debug", "error", "warn",
    "info", "trace", "panic", "fatal", "critical", "high", "medium", "low",
    "min", "max", "avg", "sum", "count", "len", "size", "width", "height",
    "top", "bottom", "left", "right", "center", "middle", "front", "back",
    "first", "last", "next", "prev", "previous", "current", "active", "inactive",
    "enable", "disable", "on", "off", "true", "false", "yes", "no", "ok", "cancel",
    "apply", "save", "load", "open", "close", "start", "stop", "pause", "resume",
    "import", "export", "sync", "async", "await", "promise", "future", "task",
    "thread", "process", "worker", "job", "queue", "stack", "heap", "buffer",
    "stream", "pipe", "channel", "socket", "port", "host", "url", "uri", "path",
    "file", "dir", "folder", "drive", "disk", "volume", "mount", "unmount",
    "read", "write", "exec", "run", "eval", "parse", "format", "validate",
    "check", "verify", "assert", "expect", "assume", "require", "ensure",
    "must", "should", "could", "would", "may", "might", "shall", "will",
    "can", "cannot", "able", "unable", "possible", "impossible", "always", "never",
    "sometimes", "often", "rarely", "usually", "normally", "typically", "generally",
    # Very generic tech terms
    "service", "system", "platform", "framework", "library", "tool", "utility",
    "component", "module", "package", "plugin", "extension", "addon", "add-on",
    "feature", "function", "method", "class", "object", "instance", "type", "interface",
    "protocol", "standard", "spec", "specification", "implementation", "impl",
    "abstract", "concrete", "virtual", "override", "inherit", "polymorphic",
    "static", "dynamic", "runtime", "compile", "compile-time", "design", "architect",
    "pattern", "pattern", "singleton", "factory", "builder", "observer", "strategy",
    "adapter", "decorator", "facade", "proxy", "bridge", "composite", "iterator",
    "visitor", "state", "command", "memento", "mediator", "chain", "responsibility",
    "template", "method", "factory", "prototype", "flyweight", "pool", "object",
    "resource", "manager", "container", "registry", "repository", "dao", "dto",
    "entity", "value", "object", "aggregate", "root", "domain", "event", "command",
    "query", "handler", "bus", "dispatcher", "listener", "subscriber", "publisher",
    "topic", "partition", "offset", "consumer", "producer", "broker", "cluster",
    "node", "replica", "shard", "leader", "follower", "quorum", "consensus",
    "raft", "paxos", "zookeeper", "etcd", "consul", "vault", "config", "secret",
    "key", "value", "store", "cache", "redis", "memcached", "database", "dbms",
    "table", "column", "row", "index", "primary", "foreign", "key", "unique",
    "constraint", "trigger", "view", "procedure", "function", "transaction",
    "commit", "rollback", "isolation", "serializable", "read", "committed",
    "uncommitted", "repeatable", "snapshot", "lock", "deadlock", "timeout",
    "retry", "backoff", "circuit", "breaker", "bulkhead", "rate", "limit",
    "throttle", "quota", "token", "bucket", "leaky", "sliding", "window",
    "fixed", "rolling", "exponential", "jitter", "random", "uniform", "normal",
    "distribution", "mean", "median", "mode", "std", "variance", "deviation",
    "correlation", "regression", "classification", "clustering", "supervised",
    "unsupervised", "reinforcement", "learning", "training", "inference", "prediction",
    "model", "parameter", "weight", "bias", "gradient", "descent", "optimizer",
    "loss", "accuracy", "precision", "recall", "f1", "auc", "roc", "confusion",
    "matrix", "cross", "validation", "fold", "stratified", "kfold", "leave",
    "one", "out", "grid", "search", "random", "bayesian", "hyperparameter",
    "tuning", "early", "stopping", "checkpoint", "epoch", "batch", "mini",
    "learning", "rate", "momentum", "decay", "schedule", "warmup", "cosine",
    "step", "plateau", "reduce", "on", "metric", "monitor", "tensorboard",
    "wandb", "mlflow", "neptune", "comet", "dvc", "git", "dvc", "dags",
    "airflow", "prefect", "dagster", "luigi", "celery", "rq", "huey",
    "dramatiq", "fastapi", "django", "flask", "starlette", "pydantic", "sqlalchemy",
    "alembic", "asyncpg", "psycopg2", "redis", "motor", "beanie", "odmantic",
    "tortoise", "orm", "prisma", "typeorm", "sequelize", "knex", "bookshelf",
    "mongoose", "graphql", "rest", "grpc", "protobuf", "avro", "thrift",
    "openapi", "swagger", "postman", "insomnia", "curl", "httpie", "requests",
    "httpx", "aiohttp", "httplib", "urllib", "urllib3", "websocket", "socketio",
    "sse", "eventsource", "polling", "long", "short", "server", "sent", "events",
    "oauth", "oidc", "jwt", "jws", "jwe", "jwk", "jwa", "jku", "x5c", "x5t",
    "kid", "alg", "typ", "cty", "crit", "aud", "iss", "sub", "iat", "exp",
    "nbf", "jti", "scope", "claim", "grant", "authorization", "authentication",
    "password", "username", "email", "phone", "sms", "totp", "hotp", "mfa",
    "2fa", "sso", "saml", "ldap", "active", "directory", "kerberos", "ntlm",
    "spnego", "gssapi", "sasl", "scram", "plain", "login", "cram", "md5",
    "sha", "sha1", "sha256", "sha512", "hmac", "pbkdf2", "bcrypt", "scrypt",
    "argon2", "pbkdf", "hkdf", "aes", "des", "3des", "rsa", "dsa", "ecdsa",
    "ed25519", "x25519", "ecdh", "dh", "dhe", "ec", "p256", "p384", "p521",
    "secp256k1", "secp256r1", "brainpool", "nist", "rfc", "ietf", "w3c",
    "iso", "iec", "ansi", "din", "bsi", "gnu", "fsf", "osi", "mit", "bsd",
    "apache", "gpl", "lgpl", "mpl", "cdl", "epl", "cpl", "qpl", "zlib",
    "png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "bmp", "tiff", "tif",
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp",
    "csv", "tsv", "json", "xml", "yaml", "yml", "toml", "ini", "cfg", "conf",
    "config", "properties", "env", "dotenv", "sh", "bash", "zsh", "fish",
    "powershell", "cmd", "bat", "ps1", "py", "pyw", "pyc", "pyo", "pyd",
    "ipynb", "md", "markdown", "rst", "txt", "log", "out", "err", "stdin",
    "stdout", "stderr", "pipe", "redirect", "append", "heredoc", "here",
    "string", "variable", "export", "unset", "alias", "function", "source",
    "which", "type", "command", "builtin", "enable", "disable", "hash",
    "help", "man", "info", "apropos", "whatis", "whereis", "locate", "find",
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "awk", "perl",
    "python", "ruby", "php", "node", "npm", "yarn", "pnpm", "bun", "deno",
    "go", "rust", "cargo", "java", "maven", "gradle", "kotlin", "scala",
    "sbt", "dotnet", "nuget", "csproj", "sln", "vb", "fs", "ml", "mli",
    "cpp", "cxx", "cc", "c", "h", "hpp", "hxx", "hh", "inl", "asm", "s",
    "rs", "toml", "lock", "cargo", "crates", "io", "github", "gitlab",
    "bitbucket", "sourceforge", "launchpad", "savannah", "gnu", "fsf",
    "apache", "eclipse", "jetbrains", "intellij", "pycharm", "webstorm",
    "clion", "rider", "goland", "datagrip", "rubymine", "phpstorm", "appcode",
    "vscode", "vscodium", "cursor", "windsurf", "zed", "helix", "kakoune",
    "vis", "micro", "nano", "vim", "neovim", "emacs", "spacemacs", "doom",
    "tmux", "screen", "zellij", "byobu", "dtach", "abduco", "dvtm",
    "docker", "podman", "containerd", "crio", "runc", "crun", "kata",
    "gvisor", "firecracker", "kvm", "qemu", "virtualbox", "vmware", "parallels",
    "hyperv", "xen", "lxc", "systemd", "nspawn", "machinectl", "cgroup",
    "cgroupfs", "cgroup2", "unified", "hierarchy", "slice", "scope", "service",
    "socket", "device", "mount", "automount", "swap", "target", "timer",
    "path", "slice", "scope", "service", "socket", "device", "mount", "automount",
    "swap", "target", "timer", "path", "generated", "static", "dynamic",
    "transient", "generator", "fstab", "crypttab", "initramfs", "initrd",
    "kernel", "module", "parameter", "sysctl", "proc", "sys", "dev", "run",
    "var", "tmp", "etc", "usr", "bin", "sbin", "lib", "lib64", "lib32",
    "libx32", "opt", "srv", "home", "root", "boot", "efi", "esp", "grub",
    "uefi", "bios", "mbr", "gpt", "partition", "filesystem", "ext4", "xfs",
    "btrfs", "zfs", "f2fs", "ntfs", "fat32", "exfat", "hfs", "apfs", "reiserfs",
    "jfs", "minix", "msdos", "vfat", "iso9660", "udf", "squashfs", "cramfs",
    "romfs", "ramfs", "tmpfs", "devpts", "devtmpfs", "sysfs", "procfs",
    "debugfs", "tracefs", "securityfs", "selinux", "apparmor", "smack", "tomoyo",
    "capability", "namespace", "cgroup", "user", "pid", "net", "ipc", "uts",
    "mnt", "time", "cgroup", "seccomp", "landlock", "bpf", "ebpf", "xdp",
    "tc", "clsact", "ingress", "egress", "ingress", "egress", "classifier",
    "action", "police", "mirror", "redirect", "drop", "pass", "continue",
    "goto", "return", "break", "continue", "fallthrough", "switch", "case",
    "default", "if", "else", "elif", "for", "while", "do", "until", "foreach",
    "in", "range", "zip", "enumerate", "reversed", "sorted", "map", "filter",
    "reduce", "fold", "scan", "flatmap", "concat", "chain", "cycle", "repeat",
    "take", "drop", "skip", "limit", "head", "tail", "init", "last", "nth",
    "index", "find", "rfind", "position", "rposition", "contains", "starts",
    "ends", "with", "split", "rsplit", "partition", "rpartition", "strip",
    "lstrip", "rstrip", "trim", "ltrim", "rtrim", "replace", "replacen",
    "to", "lower", "upper", "casefold", "capitalize", "title", "swapcase",
    "center", "ljust", "rjust", "zfill", "expandtabs", "encode", "decode",
    "join", "splitlines", "format", "format_map", "translate", "maketrans",
    "isalnum", "isalpha", "isascii", "isdecimal", "isdigit", "isidentifier",
    "islower", "isnumeric", "isprintable", "isspace", "istitle", "isupper",
    "isinstance", "issubclass", "callable", "iterable", "iterator", "generator",
    "coroutine", "async", "await", "yield", "from", "import", "as", "global",
    "nonlocal", "del", "pass", "raise", "assert", "with", "match", "case",
    "try", "except", "finally", "else", "lambda", "def", "class", "return",
    "yield", "global", "nonlocal", "del", "pass", "raise", "assert", "with",
    "match", "case", "try", "except", "finally", "else", "lambda", "def",
    "class", "return",
}


# Configurable minimum alias length (after normalization)
MIN_ALIAS_LENGTH = 2


def _build_existing_alias_index(catalog: AliasCatalog, domain: AliasDomain) -> dict[str, set[str]]:
    """Build index: normalized_alias -> set of canonical_keys that own it (within domain)."""
    definition = catalog.domains[domain]
    index: dict[str, set[str]] = {}
    for entry in definition.entries:
        # Include the canonical display name as an "alias" for collision checking
        for alias in (*entry.aliases, normalize_text_func(entry.display)):
            index.setdefault(alias, set()).add(entry.key)
    return index


def _build_canonical_display_index(catalog: AliasCatalog, domain: AliasDomain) -> set[str]:
    """Build set of normalized canonical display names within domain."""
    definition = catalog.domains[domain]
    return {normalize_text_func(entry.display) for entry in definition.entries}


def validate_proposed_aliases(
    catalog: AliasCatalog,
    domain: AliasDomain,
    canonical_key: str,
    canonical_display: str,
    existing_aliases: list[str],
    proposed_aliases: list[str],
    min_length: int = MIN_ALIAS_LENGTH,
    denylist: set[str] | None = None,
) -> EntityValidationReport:
    """
    Validate proposed aliases for a single entity within a domain.

    Checks performed (domain-scoped only):
    1. Within-domain uniqueness: reject if normalized alias already belongs to a DIFFERENT
       canonical_key within the same domain.
    2. Canonical collision: reject if normalized alias equals another entity's canonical
       display name within the same domain.
    3. Format sanity: reject aliases that are too short or in denylist.
    """
    denylist = denylist or GENERIC_DENYLIST

    # Build indexes for this domain
    alias_index = _build_existing_alias_index(catalog, domain)
    canonical_display_index = _build_canonical_display_index(catalog, domain)

    results: list[ValidationResult] = []

    for proposed in proposed_aliases:
        normalized = normalize_text_func(proposed)

        # Check format sanity
        if len(normalized) < min_length:
            results.append(ValidationResult(
                proposed_alias=proposed,
                normalized_alias=normalized,
                status="rejected",
                reason=f"alias too short (min {min_length} chars after normalization)",
            ))
            continue

        if normalized in denylist:
            results.append(ValidationResult(
                proposed_alias=proposed,
                normalized_alias=normalized,
                status="rejected",
                reason=f"alias in generic denylist",
            ))
            continue

        # Check within-domain uniqueness (alias already owned by different entity)
        owners = alias_index.get(normalized)
        if owners and canonical_key not in owners:
            results.append(ValidationResult(
                proposed_alias=proposed,
                normalized_alias=normalized,
                status="rejected",
                reason=f"normalized alias already belongs to different entity in same domain: {sorted(owners)}",
            ))
            continue

        # Check canonical display collision
        if normalized in canonical_display_index:
            # Check if it's this entity's own display name (that's fine)
            if normalized != normalize_text_func(canonical_display):
                results.append(ValidationResult(
                    proposed_alias=proposed,
                    normalized_alias=normalized,
                    status="rejected",
                    reason=f"normalized alias collides with another entity's canonical display name in same domain",
                ))
                continue

        # Check if it's already an existing alias for this entity (idempotency)
        if normalized in existing_aliases:
            results.append(ValidationResult(
                proposed_alias=proposed,
                normalized_alias=normalized,
                status="rejected",
                reason=f"alias already exists for this entity",
            ))
            continue

        # All checks passed
        results.append(ValidationResult(
            proposed_alias=proposed,
            normalized_alias=normalized,
            status="accepted",
            reason="passed all validation checks",
            canonical_key=canonical_key,
        ))

    return EntityValidationReport(
        domain=domain,
        canonical_key=canonical_key,
        canonical_display=canonical_display,
        existing_aliases=existing_aliases,
        proposed_aliases=proposed_aliases,
        results=results,
    )


def validate_domain(
    catalog: AliasCatalog,
    domain: AliasDomain,
    proposals: dict[str, list[str]],  # canonical_key -> proposed_aliases
) -> DomainValidationReport:
    """Validate all proposed aliases for a domain."""
    definition = catalog.domains[domain]
    entity_reports: list[EntityValidationReport] = []

    for entry in definition.entries:
        proposed = proposals.get(entry.key, [])
        if not proposed:
            continue

        report = validate_proposed_aliases(
            catalog=catalog,
            domain=domain,
            canonical_key=entry.key,
            canonical_display=entry.display,
            existing_aliases=entry.aliases,
            proposed_aliases=proposed,
        )
        entity_reports.append(report)

    return DomainValidationReport(
        domain=domain,
        entity_reports=entity_reports,
    )


def validate_all_domains(
    catalog: AliasCatalog,
    proposals: dict[AliasDomain, dict[str, list[str]]],
) -> dict[AliasDomain, DomainValidationReport]:
    """Validate proposed aliases across all domains."""
    reports: dict[AliasDomain, DomainValidationReport] = {}
    for domain in proposals:
        reports[domain] = validate_domain(catalog, domain, proposals[domain])
    return reports


__all__ = [
    "ValidationResult",
    "EntityValidationReport",
    "DomainValidationReport",
    "validate_proposed_aliases",
    "validate_domain",
    "validate_all_domains",
    "GENERIC_DENYLIST",
    "MIN_ALIAS_LENGTH",
]