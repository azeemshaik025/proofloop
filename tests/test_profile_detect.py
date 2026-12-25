import json

import pytest

from teruji.profile.check import differences, sections, sentences
from teruji.profile.detect import detect, in_words

SPEC = """openapi: 3.0.3
paths: {/a: {get: {}}}
components: {securitySchemes: {token: {type: http, scheme: bearer}}}
"""


def project(folder, **files):
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return detect(folder)


def package(*names, dev=()):
    return json.dumps({"dependencies": dict.fromkeys(names, "1"), "devDependencies": dict.fromkeys(dev, "1")})


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("pyproject.toml", '[project]\ndependencies = ["fastapi>=1", "psycopg[binary]>=3"]', ("python", "fastapi", "postgresql")),
        ("pyproject.toml", '[tool.poetry.dependencies]\nflask = "^3"\npymysql = "*"', ("python", "flask", "mysql")),
        ("requirements/base.txt", "# web\nDjango==5.1\npsycopg2-binary\n", ("python", "django", "postgresql")),
        ("package.json", package("express", "@nestjs/core", "pg"), ("javascript", "nestjs", "postgresql")),
        ("package.json", package("express", "mongoose", dev=["typescript"]), ("typescript", "express", "mongodb")),
        ("go.mod", "require (\n\tgithub.com/labstack/echo/v4 v4.1.0\n\tgithub.com/jackc/pgx/v5 v5.0.0\n)", ("go", "echo", "postgresql")),
        ("go.mod", "require github.com/gin-gonic/gin v1.9.0\n", ("go", "gin", None)),
        ("pom.xml", "<artifactId>spring-boot-starter-web</artifactId><artifactId>postgresql</artifactId>", ("java", "spring", "postgresql")),
        ("build.gradle.kts", 'implementation("org.springframework.boot:spring-boot-starter-web")\nruntimeOnly("com.mysql:mysql-connector-j:9.1")', ("java", "spring", "mysql")),
        ("Gemfile", "gem 'rails', '~> 8'\ngem \"pg\"\n", ("ruby", "rails", "postgresql")),
        ("composer.json", '{"require": {"laravel/framework": "^11"}}', ("php", "laravel", None)),
        ("Cargo.toml", '[dependencies]\naxum = "0.8"\nsqlx = {version = "0.8", features = ["postgres"]}', ("rust", "axum", "postgresql")),
        ("Api.csproj", '<Project Sdk="Microsoft.NET.Sdk.Web"><PackageReference Include="Npgsql" /></Project>', ("c#", "asp.net", "postgresql")),
        ("pyproject.toml", '[project]\ndependencies = ["pyramid>=2"]\n[project.optional-dependencies]\npostgresql = ["psycopg2-binary"]', ("python", "pyramid", "postgresql")),
        ("pyproject.toml", '[project]\ndependencies = ["cliff"]\n[project.optional-dependencies]\nserver = ["django>=5.2"]', ("python", "django", None)),
        ("composer.json", '{"require": {"mezzio/mezzio": "^3"}}', ("php", "mezzio", None)),
        ("shop.gemspec", 'gem.add_runtime_dependency "webmachine", "~> 2.0"\ngem.add_dependency("pg")', ("ruby", "webmachine", "postgresql")),
        ("go.mod", "require (\n\tgithub.com/julienschmidt/httprouter v1.3.0\n\tgithub.com/lib/pq v1.10.0\n)", ("go", "httprouter", "postgresql")),
        ("go.mod", "require (\n\tgithub.com/go-openapi/loads v0.22.0\n\tgorm.io/driver/postgres v1.5.0\n)", ("go", "go-swagger", "postgresql")),
        ("pom.xml", "<artifactId>spring-boot-starter-webmvc</artifactId><artifactId>postgresql</artifactId>", ("java", "spring", "postgresql")),
    ],
)  # fmt: skip
def test_reads_the_stack_of_a_backend(tmp_path, name, text, expected):
    found = project(tmp_path, **{name: text})
    assert (found.language, found.framework, found.database) == expected
    assert found.kind == "api-backend"


def test_an_indirect_go_dependency_is_not_a_choice_of_the_project(tmp_path):
    text = "require github.com/gin-gonic/gin v1.9.0\nrequire (\n\tgo.mongodb.org/mongo-driver v1.7.0 // indirect\n)\n"
    assert project(tmp_path, **{"go.mod": text}).database is None


@pytest.mark.parametrize(
    ("names", "kinds"),
    [
        (["next", "react-dom", "wagmi"], ["wallet-frontend", "web-frontend"]),
        (["react-dom"], ["web-frontend"]),
        (["react-dom", "express"], ["api-backend", "web-frontend"]),
        (["lodash"], []),
    ],
)
def test_tells_kinds_apart(tmp_path, names, kinds):
    assert list(project(tmp_path, **{"package.json": package(*names)}).kinds) == kinds


def test_a_project_that_has_everything_can_be_tested(tmp_path):
    found = project(
        tmp_path,
        **{
            "package.json": package("express", "pg", "stripe"),
            "Dockerfile": "",
            "docs/api.yml": SPEC,
            "README.md": "x",
        },
    )
    assert found.problems(found.kind) == [] and found.drafts == []
    assert found.login == ["http bearer"] and found.outside == ["Stripe"]


def test_says_everything_that_is_missing_or_not_supported(tmp_path):
    compose = "services: {db: {image: 'mysql:8'}, cache: {image: 'docker.io/bitnami/redis:7'}, app: {build: .}}"
    old = '{"swagger": "2.0", "paths": {"/a": {}}}'
    found = project(
        tmp_path,
        **{
            "api/package.json": package("express"),
            "compose.yml": compose,
            "api/Dockerfile": "",
            "api/swagger.json": old,
        },
    )
    assert found.database == "mysql" and found.services == ["redis"]
    assert found.drafts == ["Dockerfile", "openapi.yml"]
    assert (found.dockerfile, found.old_openapi) == ("api/Dockerfile", "api/swagger.json")
    text = "\n".join(found.problems(found.kind))
    for part in ("mysql is not", "--without redis"):
        assert part in text


GO = "require (\n\texample.com/own/router v1.0.0\n\tgithub.com/lib/pq v1.10.0\n)"


def test_the_stack_belongs_to_the_chosen_kind(tmp_path):
    files = {"package.json": package("react-dom", dev=["typescript"]), "server/go.mod": GO.split("\tgithub.com")[0]}
    found = project(tmp_path, **files)
    assert list(found.kinds) == ["web-frontend"]
    assert found.stack() == {**found.stack(), "language": "typescript", "framework": "react"}
    assert found.stack("api-backend") == {**found.stack(), "language": "go", "framework": None}
    assert "language:       go (server/go.mod)" in found.shown("api-backend")
    assert "panic: " in found.profile("api-backend")["crash_patterns"]


def test_a_framework_that_teruji_does_not_know_is_a_backend_if_it_talks_to_a_database(tmp_path):
    found = project(tmp_path, **{"package.json": package("react-dom"), "server/go.mod": GO})
    assert list(found.kinds) == ["api-backend", "web-frontend"]
    assert found.kinds["api-backend"] == "a database driver in server/go.mod"
    assert (found.language, found.framework, found.database) == ("go", None, "postgresql")
    assert found.problems(found.kind) == []


def test_a_frontend_that_talks_to_a_database_stays_a_frontend(tmp_path):
    assert list(project(tmp_path, **{"package.json": package("next", "react-dom", "pg")}).kinds) == ["web-frontend"]


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"go.mod": GO.replace("example.com/own/router", "github.com/labstack/echo/v4")}, "an API backend in Go (Echo) with PostgreSQL"),
        ({"go.mod": GO}, "an API backend in Go with PostgreSQL, on a framework that Teruji does not know"),
        ({"package.json": package("@nestjs/core", "mysql2", dev=["typescript"])}, "an API backend in TypeScript (NestJS) with MySQL"),
        ({"package.json": package("next")}, "a web frontend in JavaScript (Next)"),
    ],
)  # fmt: skip
def test_says_in_one_sentence_what_the_project_is(tmp_path, files, expected):
    found = project(tmp_path, **files)
    assert in_words(found.kind, found.stack()) == expected


def test_what_the_profile_says_about_the_stack_wins_over_what_the_code_shows(tmp_path):
    profile = project(tmp_path, **{"go.mod": GO}).profile("api-backend", {"language": "java", "framework": "", "x": 1})
    assert profile["stack"] == {"language": "java", "framework": None, "database": "postgresql", "migrations": None}
    assert profile["memory"] == "1g" and "Exception in thread" in profile["crash_patterns"]


def test_the_database_of_an_image_with_an_extension_is_not_supported_yet(tmp_path):
    compose = "services: {db: {image: 'pgvector/pgvector:pg17'}, app: {build: .}}"
    found = project(tmp_path, **{"package.json": package("express", "pg"), "compose.yml": compose})
    assert found.database == "postgresql"
    assert found.problems("api-backend") == [
        "The database image in compose.yml has pgvector. Teruji's PostgreSQL does not have that extension yet."
    ]


def test_the_dockerfile_in_the_top_folder_is_the_projects_own(tmp_path):
    found = project(tmp_path, **dict.fromkeys(["Dockerfile", "docker/local-postgres/Dockerfile"], ""))
    assert found.dockerfile == "Dockerfile" and "Dockerfile" not in found.drafts


@pytest.mark.parametrize(("name", "kind"), [("express", "web-frontend"), ("lodash", None), ("lodash", "api-backend")])
def test_a_kind_that_the_code_does_not_show_still_gets_an_answer(tmp_path, name, kind):
    assert "language:       javascript (package.json)" in project(tmp_path, **{"package.json": package(name)}).shown(
        kind
    )


def test_a_backend_beside_a_frontend_keeps_its_own_language(tmp_path):
    text = GO.replace("example.com/own/router", "github.com/go-chi/chi")
    found = project(tmp_path, **{"package.json": package("react-dom"), "server/go.mod": text})
    assert (found.kind, found.language, found.framework) == ("api-backend", "go", "chi")
    assert found.stack("web-frontend") == {**found.stack(), "language": "javascript", "framework": "react"}


def test_a_project_without_a_database_cannot_be_tested(tmp_path):
    found = project(tmp_path, **{"package.json": package("express"), "README.md": "x"})
    assert [p for p in found.problems("api-backend") if "No database was found" in p]


def test_what_the_app_can_do_without_does_not_stop_it(tmp_path):
    extras = '[project.optional-dependencies]\npostgresql = ["psycopg2"]\nmysql = ["mysqlclient"]\ncache = ["redis"]'
    found = project(
        tmp_path,
        **{
            "pyproject.toml": f'[project]\ndependencies = ["flask", "pika"]\n{extras}',
            "docs/requirements.txt": "elasticsearch\n",
            "docs/package.json": package("vue"),
            "scripts/requirements.txt": "openai\npymongo\n",
        },
    )
    assert (found.database, found.services, found.optional) == ("postgresql", ["rabbitmq"], ["mysql", "redis"])
    assert list(found.kinds) == ["api-backend"] and found.outside == []
    assert "optional:       mysql (pyproject.toml), redis (pyproject.toml)" in found.shown()


def test_poetry_marks_what_is_optional(tmp_path):
    text = '[tool.poetry.dependencies]\nflask = "^3"\npsycopg = "^3"\nredis = {version = "^5", optional = true}'
    found = project(tmp_path, **{"pyproject.toml": text})
    assert (found.services, found.optional) == ([], ["redis"])


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["Dockerfile-mysql", "Dockerfile-postgres"], "Dockerfile-postgres"),
        (["Dockerfile.slim", "docker/Dockerfile"], "docker/Dockerfile"),
        (["ops/web.Dockerfile"], "ops/web.Dockerfile"),
        (["Dockerfile.md"], None),
    ],
)
def test_a_dockerfile_can_have_a_longer_name(tmp_path, names, expected):
    found = project(tmp_path, **dict.fromkeys(names, ""))
    assert found.dockerfile == expected and "Dockerfile" in found.drafts


def test_manage_py_is_only_django_in_a_django_project(tmp_path):
    files = {"requirements.txt": "flask\n", "app/manage.py": "", "app/migrations/alembic.ini": ""}
    assert project(tmp_path, **files).migrations == "alembic"
    assert project(tmp_path, **{"requirements.txt": "django\n"}).migrations == "django"


def test_docs_are_what_people_read_about_the_app(tmp_path):
    files = ["README.md", "docs/rules.markdown", "AGENTS.md", "CLAUDE.md", "CONTRIBUTORS.rst", ".github/SUPPORT.md"]
    found = project(tmp_path, **dict.fromkeys([*files, "lib/shop/web/doc/views/index/pay.md"], "Be right."))
    assert found.docs == ["README.md", "docs/rules.markdown", "lib/shop/web/doc/views/index/pay.md"]
    assert "3 files, 6 words, such as README.md" in found.shown()


def test_says_what_it_cannot_know(tmp_path):
    shown = project(tmp_path, **{"package.json": package("express", "pg")}).shown()
    assert "login:          unknown without an OpenAPI 3 file" in shown
    assert "outside APIs:   none; only known packages are checked" in shown
    shown = project(tmp_path, **{"openapi.yml": "openapi: 3.0.3\npaths: {/a: {get: {}}}"}).shown()
    assert "login:          not described in the API file" in shown


def test_other_kinds_are_named_but_not_supported(tmp_path):
    found = project(tmp_path, **{"package.json": package("vue")})
    assert found.framework == "vue"
    assert found.problems(found.kind) == ["Teruji cannot test a web frontend yet, only an API backend."]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("package.json", '{"dependencies": [{"name": "express"}]}'),
        ("pyproject.toml", "[project]\ndependencies = [1]"),
        ("package.json", '{"dependencies": ' + "[" * 3_000_000),
        ("openapi.json", '{"openapi": "3.0.0", "x": ' + "[" * 3_000_000),
    ],
)
def test_a_file_that_is_not_what_its_name_says_is_left_alone(tmp_path, name, text):
    found = project(tmp_path, **{name: text})
    assert found.kinds == {} and found.openapi is None


def test_broken_files_secrets_and_other_peoples_code_are_left_alone(tmp_path):
    found = project(
        tmp_path,
        **{
            "package.json": "{", "go.mod": "", "openapi.yml": "openapi: 3.0.0\n  bad: [", "compose.yml": "- x",
            "node_modules/x/package.json": package("express"), "tests/package.json": package("express"),
        },
    )  # fmt: skip
    (tmp_path / ".env").symlink_to("/nowhere")
    assert found.kinds == {} and found.openapi is None
    assert detect(tmp_path).problems(None) == ["No known framework was found."]


@pytest.mark.parametrize(("times", "expected"), [(2, ("openapi.yml", "mysql")), (2000, (None, None))])
def test_a_file_that_its_aliases_make_far_larger_is_not_read(tmp_path, times, expected):
    more = f"x-a: &a {'x' * 1000}\nx-b: [{'*a, ' * times}]\n"
    compose = "services: {db: {image: 'mysql:8'}}\n"
    found = project(tmp_path, **{"openapi.yml": SPEC + more, "compose.yml": compose + more})
    assert (found.openapi, found.database) == expected


@pytest.mark.parametrize(
    ("read", "text"),
    [
        ("go.mod", "module x\n " + "./" * 100_000),
        ("go.mod", "module x\n " + "a." * 100_000),
        ("go.mod", "\n" * 200_000 + "x"),
        ("go.mod", "\tgithub.com/a/b v" + "1" * 400_000 + " // indirect"),
        ("Gemfile", "\n" * 200_000 + "x"),
        ("schema.prisma", "datasource " * 60_000),
        ("schema.prisma", "datasource db {\n" * 60_000),
        (sections, "# a" + " #" * 100_000 + "x"),
        (sections, "# a" + " " * 200_000 + "x"),
        (sections, "# a\n\nb\n\n" * 20_000),
        (lambda text: sentences(text, rst=True), "a" + " " * 200_000 + "b"),
        (lambda text: sentences(text, rst=True), " " * 200_000 + "b"),
        (
            lambda text: differences({"a": {"shown": text, "validators": ["api spec"]}}),
            "- api spec: a\n\n- GET /" + "a" * 200_000,
        ),
    ],
)
def test_no_text_in_a_project_keeps_teruji_busy(read, text, tmp_path, two_seconds):
    if isinstance(read, str):
        project(tmp_path, **{"package.json": package("express"), read: text})
    else:
        read(text)


def test_many_small_files_do_not_keep_teruji_busy(tmp_path, two_seconds):
    project(tmp_path, **{f"{n}.yml": "\n" * 5000 for n in range(40)})
