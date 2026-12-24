"""Works out what a project is from its files, without AI: its kind, stack, and what is missing to test it."""

import json
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from teruji.kit import CRASH_PATTERNS, DATABASES, SERVICES
from teruji.pack import KINDS

DEPTH = 8
MAX_BYTES = 5_000_000
SKIP = {
    "node_modules", "vendor", "dist", "build", "target", "test", "tests", "__tests__", "spec", "fixtures",
    "example", "examples", "e2e",
}  # fmt: skip
ASIDE = {"docs", "doc", "scripts"}  # what a manifest in here asks for, the app does not need
NOT_DOCS = {
    "changelog", "contributing", "contributors", "code_of_conduct", "license", "security", "agents", "claude", "gemini",
    "pull_request_template", "issue_template",
}  # fmt: skip

LANGUAGES = {
    "package.json": "javascript", "pyproject.toml": "python", "requirements.txt": "python", "Pipfile": "python",
    "go.mod": "go", "pom.xml": "java", "build.gradle": "java", "build.gradle.kts": "java", "Gemfile": "ruby",
    ".gemspec": "ruby", "composer.json": "php", "Cargo.toml": "rust", ".csproj": "c#", "mix.exs": "elixir",
}  # fmt: skip

# Dependency: name. The first match in a manifest wins, so a framework stands before what it is built on.
BACKENDS = {
    "django": "django", "fastapi": "fastapi", "flask": "flask", "litestar": "litestar", "aiohttp": "aiohttp",
    "pyramid": "pyramid",
    "@nestjs/core": "nestjs", "fastify": "fastify", "koa": "koa", "hono": "hono", "@hapi/hapi": "hapi",
    "express": "express",
    "github.com/gin-gonic/gin": "gin", "github.com/labstack/echo": "echo", "github.com/gofiber/fiber": "fiber",
    "github.com/go-chi/chi": "chi", "github.com/gorilla/mux": "gorilla",
    "github.com/julienschmidt/httprouter": "httprouter",
    "github.com/go-openapi/loads": "go-swagger",  # only its servers load the API file, its clients do not
    "spring-boot-starter-web": "spring", "spring-boot-starter-webmvc": "spring",
    "spring-boot-starter-webflux": "spring", "quarkus-rest": "quarkus", "quarkus-resteasy": "quarkus",
    "micronaut-http-server-netty": "micronaut",
    "rails": "rails", "sinatra": "sinatra", "webmachine": "webmachine",
    "laravel/framework": "laravel", "symfony/framework-bundle": "symfony", "mezzio/mezzio": "mezzio",
    "axum": "axum", "actix-web": "actix", "rocket": "rocket", "microsoft.net.sdk.web": "asp.net", "phoenix": "phoenix",
}  # fmt: skip
WALLETS = {
    "wagmi": "wagmi", "@rainbow-me/rainbowkit": "rainbowkit", "@reown/appkit": "appkit", "connectkit": "connectkit",
    "@solana/wallet-adapter-react": "solana wallet adapter", "@mysten/dapp-kit": "sui dapp kit",
    "@starknet-react/core": "starknet react", "get-starknet": "get-starknet", "@tonconnect/ui-react": "ton connect",
}  # fmt: skip
FRONTENDS = {
    "next": "next", "nuxt": "nuxt", "@sveltejs/kit": "sveltekit", "@angular/core": "angular", "astro": "astro",
    "react-dom": "react", "vue": "vue", "svelte": "svelte", "solid-js": "solid",
}  # fmt: skip
STORES = {
    "postgresql": [
        "psycopg", "psycopg2", "psycopg2-binary", "psycopg-binary", "asyncpg", "pg", "postgres", "pg-promise",
        "@prisma/adapter-pg", "github.com/lib/pq", "github.com/jackc/pgx", "gorm.io/driver/postgres", "postgresql",
        "tokio-postgres", "npgsql", "npgsql.entityframeworkcore.postgresql", "postgrex", "r2dbc-postgresql",
        "quarkus-jdbc-postgresql",
    ],
    "mysql": [
        "mysqlclient", "pymysql", "aiomysql", "mysql", "mysql2", "github.com/go-sql-driver/mysql",
        "gorm.io/driver/mysql", "mysql-connector-j", "mysql-connector-java", "mariadb", "mariadb-java-client",
        "pomelo.entityframeworkcore.mysql", "myxql",
    ],
    "mongodb": [
        "pymongo", "motor", "mongoengine", "mongodb", "mongoose", "go.mongodb.org/mongo-driver", "mongoid",
        "spring-boot-starter-data-mongodb", "mongodb.driver",
    ],
    "sqlite": [
        "sqlite3", "better-sqlite3", "aiosqlite", "github.com/mattn/go-sqlite3", "gorm.io/driver/sqlite",
        "sqlite-jdbc", "microsoft.entityframeworkcore.sqlite", "modernc.org/sqlite", "github.com/glebarez/sqlite",
    ],
    "sql server": ["mssql", "pymssql", "mssql-jdbc", "microsoft.entityframeworkcore.sqlserver"],
    "redis": [
        "redis", "ioredis", "aioredis", "django-redis", "bullmq", "bull", "sidekiq", "github.com/redis/go-redis",
        "github.com/go-redis/redis", "spring-boot-starter-data-redis", "stackexchange.redis", "predis/predis",
    ],
    "rabbitmq": ["pika", "aio-pika", "amqplib", "github.com/rabbitmq/amqp091-go", "spring-boot-starter-amqp", "bunny"],
    "kafka": ["kafka-python", "aiokafka", "confluent-kafka", "kafkajs", "github.com/segmentio/kafka-go",
              "spring-kafka", "rdkafka"],
    "elasticsearch": ["elasticsearch", "@elastic/elasticsearch", "github.com/elastic/go-elasticsearch"],
}  # fmt: skip
SQL = ("postgresql", "mysql", "sql server")  # an app that knows several of them runs on any one
MAIN = ("postgresql", "mysql", "sql server", "mongodb", "sqlite")  # the most likely main database first
IMAGES = {
    "postgres": "postgresql", "postgis": "postgresql", "pgvector": "postgresql", "timescaledb": "postgresql",
    "mysql": "mysql", "mariadb": "mysql", "mongo": "mongodb", "redis": "redis", "valkey": "redis",
    "rabbitmq": "rabbitmq", "kafka": "kafka", "redpanda": "kafka", "elasticsearch": "elasticsearch",
    "opensearch": "elasticsearch",
}  # fmt: skip
EXTENSIONS = ("postgis", "pgvector", "timescaledb")  # images of PostgreSQL with more in it than Teruji's has
PRISMA = {"postgresql": "postgresql", "postgres": "postgresql", "cockroachdb": "postgresql", "mysql": "mysql",
          "sqlite": "sqlite", "mongodb": "mongodb", "sqlserver": "sql server"}  # fmt: skip
OUTSIDE = {
    "stripe": "Stripe", "github.com/stripe/stripe-go": "Stripe", "stripe-java": "Stripe", "twilio": "Twilio",
    "@sendgrid/mail": "SendGrid", "sendgrid": "SendGrid", "resend": "Resend", "openai": "OpenAI",
    "anthropic": "Anthropic", "@anthropic-ai/sdk": "Anthropic", "boto3": "AWS", "aws-sdk": "AWS",
    "@aws-sdk/client-s3": "AWS", "github.com/aws/aws-sdk-go-v2": "AWS", "firebase-admin": "Firebase",
}  # fmt: skip
MIGRATIONS = {
    "manage.py": "django", "alembic.ini": "alembic", "schema.prisma": "prisma", "knexfile.js": "knex",
    "knexfile.ts": "knex", "drizzle.config.ts": "drizzle", ".sequelizerc": "sequelize", "ormconfig.json": "typeorm",
    "artisan": "laravel",
}  # fmt: skip
NODE = ["triggerUncaughtException", "UnhandledPromiseRejection", "Internal Server Error"]
CRASHES = {
    "python": CRASH_PATTERNS,
    "javascript": NODE,
    "typescript": NODE,
    "go": ["panic: ", "http: panic serving"],
    "java": ["Exception in thread", "Servlet.service() for servlet"],
    "rust": ["panicked at"],
    "php": ["PHP Fatal error"],
    "c#": ["Unhandled exception"],
}
MEMORY = {"java": "1g", "c#": "1g"}
WORDS = {
    "api-backend": "an API backend", "wallet-frontend": "a frontend with wallet support",
    "web-frontend": "a web frontend",
}  # fmt: skip
SPELLED = {
    "javascript": "JavaScript", "typescript": "TypeScript", "php": "PHP", "c#": "C#", "postgresql": "PostgreSQL",
    "mysql": "MySQL", "mongodb": "MongoDB", "sqlite": "SQLite", "sql server": "SQL Server", "fastapi": "FastAPI",
    "nestjs": "NestJS", "asp.net": "ASP.NET", "aiohttp": "aiohttp", "go-swagger": "go-swagger",
    "httprouter": "httprouter", "wagmi": "wagmi",
}  # fmt: skip


@dataclass
class Found:
    kinds: dict[str, str] = field(default_factory=dict)  # each kind that fits, and why, the likeliest first
    language: str | None = None
    framework: str | None = None
    database: str | None = None
    migrations: str | None = None
    login: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    optional: list[str] = field(default_factory=list)  # services that the app can use and does not need
    outside: list[str] = field(default_factory=list)
    openapi: str | None = None
    old_openapi: str | None = None
    docs: list[str] = field(default_factory=list)
    words: int = 0  # in all docs
    dockerfile: str | None = None  # only one in the top folder is used as it is
    extension: str | None = None  # what the image of its database has and Teruji's PostgreSQL has not
    why: dict[str, str] = field(default_factory=dict)  # the file that each other finding comes from
    stacks: dict[str, tuple[str, str | None, str]] = field(default_factory=dict)  # language, framework, file by kind

    @property
    def kind(self) -> str | None:
        return next(iter(self.kinds), None)

    @property
    def drafts(self) -> list[str]:
        """What teruji needs and the project does not have, so the agent writes it into the pack."""
        there = {"Dockerfile": self.dockerfile == "Dockerfile", "openapi.yml": self.openapi}
        return [name for name, found in there.items() if not found]

    @property
    def spec_from_code(self) -> bool:
        """Then the API file describes the code, and cannot show where the code is wrong."""
        return "openapi.yml" in self.drafts and not self.old_openapi

    def unlike(self, kind: str) -> str:
        """How the code differs from a kind that somebody named. Nothing if it fits."""
        if kind in self.kinds:
            return ""
        return f"the code looks like {self.kind}" if self.kind else "the code shows no known framework"

    def stack(self, kind: str | None = None) -> dict[str, str | None]:
        """The stack of the part that is this kind. The likeliest kind if none is named."""
        language, framework, _ = self.stacks.get(kind or self.kind, (self.language, self.framework, ""))
        return {
            "language": language, "framework": framework, "database": self.database, "migrations": self.migrations
        }  # fmt: skip

    def profile(self, kind: str, said: dict | None = None) -> dict:
        """What a pack's app.yaml says about the project itself. What the profile's own `stack` says comes first."""
        stack = {k: (said or {}).get(k) or v for k, v in self.stack(kind).items()}
        settings = {"crash_patterns": CRASHES.get(stack["language"] or "", ["Internal Server Error"])}
        if stack["language"] in MEMORY:
            settings["memory"] = MEMORY[stack["language"]]
        about = {"format": 1, "kind": kind, "stack": stack, "services": self.services}
        return {**about, "drafted": self.drafts, **settings}

    def shown(self, kind: str | None = None) -> str:
        why = dict(self.why)
        if stack := self.stacks.get(kind or self.kind) or self.stacks.get(self.kind or "api-backend"):
            why |= {"language": stack[2], "framework": stack[2]}

        def listed(names: list[str]) -> str:
            return ", ".join(f"{n} ({why[n]})" for n in names) or "none"

        login = "not described in the API file" if self.openapi else "unknown without an OpenAPI 3 file"
        rows = [
            ("kind", self.kind and f"{self.kind} ({self.kinds[self.kind]})"),
            *((k, v and f"{v} ({why[k]})") for k, v in self.stack(kind).items()),
            ("other services", listed(self.services)),
            ("optional", listed(self.optional)),
            ("outside APIs", f"{listed(self.outside)}; only known packages are checked"),
            ("login", ", ".join(self.login) or login),
            ("API spec", self.openapi or (self.old_openapi and f"{self.old_openapi} (Swagger 2)")),
            (
                "docs",
                f"{len(self.docs)} file{'s' * (len(self.docs) > 1)}, {self.words:,} words, such as {self.docs[0]}"
                if self.docs
                else None,
            ),
            ("Dockerfile", self.dockerfile),
        ]
        return "\n".join(f"{name + ':':<16}{value or 'not found'}" for name, value in rows)

    def problems(self, kind: str | None) -> list[str]:
        """Why this project cannot be tested today. Each is known before any money is spent."""
        if not kind:
            return [f"No known framework was found. If you know the kind, add --kind ({', '.join(sorted(KINDS))})."]
        if kind not in KINDS:
            hint = "" if "api-backend" in self.kinds else " If it is an API backend, add --kind api-backend."
            return [f"{kind} is not supported yet, only {', '.join(sorted(KINDS))}.{hint}"]
        found = []
        supported = ", ".join(sorted(DATABASES))
        if not self.database:
            found.append(
                f"No database was found in the manifests and compose files, and only {supported} is supported."
            )
        elif self.database not in DATABASES:
            found.append(f"{self.database} is not supported yet, only {supported}.")
        elif self.extension:
            found.append(
                f"The database image in {self.why['extension']} has {self.extension}. "
                "Teruji's PostgreSQL does not have that extension yet."
            )
        found += [
            f"{s} is not supported yet. If the app starts and works without it, add --without {s}."
            for s in self.services
            if s not in SERVICES
        ]
        return found


def in_words(kind: str, stack: dict) -> str:
    """What a project is, for a person: an API backend in Go (Echo) with PostgreSQL."""
    ours = {*LANGUAGES.values(), *BACKENDS.values(), *WALLETS.values(), *FRONTENDS.values(), *STORES}
    language, framework, database = (
        SPELLED.get(word, word.capitalize() if word in ours else word)
        for word in (str(stack.get(k) or "") for k in ("language", "framework", "database"))
    )
    text = WORDS.get(kind, kind)
    if language:
        text += f" in {language}" + f" ({framework})" * bool(framework)
    if database:
        text += f" with {database}"
    return text + ", on a framework that Teruji does not know" * (kind == "api-backend" and not framework)


def files(repo: Path) -> list[Path]:
    """Files near the top come first."""

    def walk(folder: Path, depth: int) -> Iterator[Path]:
        for path in sorted(folder.iterdir()):
            if path.name.startswith(".env") or path.is_symlink():  # secrets are none of our business
                continue
            if path.is_dir():
                if depth < DEPTH and path.name.lower() not in SKIP and path.name != ".git":
                    yield from walk(path, depth + 1)
            elif path.stat().st_size <= MAX_BYTES:
                yield path

    return sorted(walk(repo, 1), key=lambda p: (len(p.parts), str(p)))


def dependencies(path: Path) -> tuple[list[str], list[str]]:
    """Names of what a manifest asks for, in lower case: needed, optional. Nothing if the file cannot be read."""
    extra: list[str] = []
    try:
        text = path.read_text(errors="replace")
        match path.name:
            case "package.json" | "composer.json":
                data = json.loads(text)
                names = [n for k in ("dependencies", "require", "devDependencies") for n in data.get(k) or {}]
            case "pyproject.toml":
                data = tomllib.loads(text)
                about, poetry = data.get("project", {}), data.get("tool", {}).get("poetry", {}).get("dependencies", {})
                extra = [n for n, v in poetry.items() if isinstance(v, dict) and v.get("optional")]
                names = [*about.get("dependencies", []), *(n for n in poetry if n not in extra)]
                extra += [n for group in about.get("optional-dependencies", {}).values() for n in group]
            case "Pipfile":
                names = list(tomllib.loads(text).get("packages", {}))
            case "Cargo.toml":
                data = tomllib.loads(text)
                asked = {**data.get("workspace", {}).get("dependencies", {}), **data.get("dependencies", {})}
                # sqlx and diesel name their database as a feature
                names = [*asked, *(f for v in asked.values() if isinstance(v, dict) for f in v.get("features", []))]
            case "go.mod":
                asked = re.findall(r"^(?:require)?\s+(\S+\.\S+/\S+) v\S+(?!.*// indirect)", text, re.M)
                names = [re.sub(r"/v\d+$", "", n) for n in asked]
            case "Gemfile":
                names = re.findall(r"^\s*gem ['\"]([^'\"]+)", text, re.M)
            case "pom.xml":
                names = re.findall(r"<artifactId>([^<]+)</artifactId>", text)
            case "build.gradle" | "build.gradle.kts":
                names = re.findall(r"['\"][\w.-]+:([\w.-]+)(?::[^'\"]*)?['\"]", text)
            case "mix.exs":
                names = re.findall(r"\{:(\w+),", text)
            case _ if path.suffix == ".gemspec":
                names = re.findall(r"add_(?:runtime_)?dependency\W+([\w-]+)", text)
            case _ if path.suffix == ".csproj":
                names = re.findall(r"(?:Sdk|Include)=\"([^\"]+)\"", text)
            case _:
                names = [line for line in text.splitlines() if re.match(r"\s*[A-Za-z]", line)]
    except (OSError, ValueError, AttributeError, TypeError):
        return [], []
    # A Python requirement also has a version and extras: `psycopg[binary]>=3`
    python = LANGUAGES.get(path.name) == "python" or path.suffix == ".txt"
    needed, extra = (
        [(re.split(r"[\s\[<>=!~;,]", n.strip())[0] if python else n).lower() for n in group] for group in (names, extra)
    )
    return needed, extra


def language(path: Path) -> str | None:
    if re.fullmatch(r"requirements.*\.txt", path.name) or (
        path.parent.name == "requirements" and path.suffix == ".txt"
    ):
        return "python"
    return LANGUAGES.get(path.name) or LANGUAGES.get(path.suffix)


def images(path: Path) -> list[str]:
    """Images of a compose file, without registry and version."""
    try:
        services = (yaml.safe_load(path.read_text()) or {}).get("services") or {}
        names = [s.get("image") for s in services.values() if isinstance(s, dict)]
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        return []
    return [n.split("@")[0].split("/")[-1].split(":")[0] for n in names if isinstance(n, str)]


def spec(path: Path) -> tuple[int, list[str]] | None:
    """The major version of an OpenAPI file, and how it says that users log in."""
    try:
        text = path.read_text()
        if not re.search(r"^[\s{]*[\"']?(openapi|swagger)[\"']?\s*:", text[:5000], re.M):
            return None
        data = json.loads(text) if path.suffix == ".json" else yaml.load(text, Loader=yaml.CSafeLoader)
        version = str(data.get("openapi") or data.get("swagger"))
        if not (version[:2] in ("2.", "3.") and data.get("paths")):
            return None
        schemes = ((data.get("components") or {}).get("securitySchemes") or {}).values()
        login = [" ".join(str(s[k]) for k in ("type", "scheme", "in", "name") if s.get(k)) for s in schemes]
        return int(version[0]), list(dict.fromkeys(login))
    except (OSError, ValueError, AttributeError, TypeError, yaml.YAMLError):
        return None


def detect(repo: Path) -> Found:
    found, everything = Found(), files(repo)
    named = {p: str(p.relative_to(repo)) for p in everything}
    manifests = [
        (p, lang, *dependencies(p))
        for p in everything
        if (lang := language(p)) and ASIDE.isdisjoint(named[p].lower().split("/")[:-1])
    ]
    manifests = [
        (p, "typescript" if p.name == "package.json" and "typescript" in needed else lang, needed, extra)
        for p, lang, needed, extra in manifests
    ]
    stores: dict[str, str] = {}
    spare: dict[str, str] = {}
    kinds: dict[str, str] = {}

    for path, lang, needed, extra in manifests:
        wanted = needed + extra
        for kind, table in (("api-backend", BACKENDS), ("wallet-frontend", WALLETS), ("web-frontend", FRONTENDS)):
            if kind in kinds or not (name := next((table[d] for d in table if d in wanted), None)):
                continue
            kinds[kind] = f"{name} in {named[path]}"
            found.stacks[kind] = (lang, name, named[path])
        for store, drivers in STORES.items():
            if any(d in needed for d in drivers):
                stores.setdefault(store, named[path])
            elif any(d in extra for d in drivers):
                spare.setdefault(store, named[path])
        for dependency, api in OUTSIDE.items():
            if dependency in needed and api not in found.outside:
                found.outside.append(api)
                found.why[api] = named[path]
    if "api-backend" not in kinds and manifests:
        # An unknown framework. The backend is the part that talks to a database, or else the part that is no frontend.
        drivers = {d for s in SQL for d in STORES[s]}
        fronts = {where for _, _, where in found.stacks.values()}
        path, lang, needed, extra = min(
            manifests, key=lambda m: (drivers.isdisjoint(m[2] + m[3]), named[m[0]] in fronts)
        )
        found.stacks["api-backend"] = (lang, None, named[path])
        if named[path] not in fronts and not drivers.isdisjoint(needed + extra):
            kinds["api-backend"] = f"a database driver in {named[path]}, and no framework that Teruji knows"
    found.kinds = {k: kinds[k] for k in ("api-backend", "wallet-frontend", "web-frontend") if k in kinds}
    if found.stacks:
        found.language, found.framework, _ = found.stacks[found.kind or "api-backend"]
    django = any("django" in needed + extra for _, _, needed, extra in manifests)

    for path in everything:
        if re.fullmatch(r"(docker-)?compose.*\.ya?ml", path.name):
            for image in images(path):
                if store := next((s for part, s in IMAGES.items() if part in image), None):
                    stores.setdefault(store, named[path])
                if extension := next((e for e in EXTENSIONS if e in image), None):
                    found.extension, found.why["extension"] = extension, named[path]
        elif path.name == "schema.prisma":
            if provider := re.search(r"datasource[^}]*provider\s*=\s*\"(\w+)\"", path.read_text(errors="replace")):
                stores.setdefault(PRISMA.get(provider[1], provider[1]), named[path])
        elif path.suffix in (".yml", ".yaml", ".json") and not found.openapi and (about := spec(path)):
            if about[0] == 3:
                found.openapi, found.login = named[path], about[1]
            else:
                found.old_openapi = found.old_openapi or named[path]
        elif path.suffix.lower() in (".md", ".markdown", ".rst", ".adoc"):
            if path.stem.lower() not in NOT_DOCS and not named[path].startswith(".github/"):
                found.docs.append(named[path])
                found.words += len(path.read_text(errors="replace").split())
        if path.name in MIGRATIONS and not found.migrations and (django or path.name != "manage.py"):
            found.migrations, found.why["migrations"] = MIGRATIONS[path.name], named[path]

    known = spare | stores
    found.database = next((s for s in MAIN if s in known), None)
    # SQLite is a file, so it needs nothing.
    others = [s for s in known if s not in (found.database, "sqlite")]
    found.optional = [s for s in others if s in SQL or s not in stores]
    found.services = [s for s in others if s not in found.optional]
    found.why |= {s: known[s] for s in others}
    if found.database:
        found.why["database"] = known[found.database]
    images_of = r"(Dockerfile([-_.].+)?|.+\.Dockerfile)(?<!\.md)(?<!\.dockerignore)"
    dockerfiles = [named[p] for p in everything if re.fullmatch(images_of, p.name)]
    found.dockerfile = min(
        dockerfiles,
        key=lambda n: (n != "Dockerfile", not re.search(r"(^|/)Dockerfile$", n), "postgres" not in n.lower()),
        default=None,
    )
    return found
