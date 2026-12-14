"""Environment, Configuration and Directory Scaffolding Smoke Tests for EduRAG.

Validates Slice 0 deliverables according to docs/master_architecture_specification.md:
1. Python version >= 3.11.
2. Settings configuration loading and default resolution.
3. ChromaDB vector database connectivity and collection operations.
4. Groq and Gemini API key availability.
5. Scaffolding directories and package structure integrity.
"""

import os
import sys
import unittest
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import chromadb
from src.config.settings import Settings, get_settings, settings


def mask_key(key: str | None) -> str:
    """Safely mask an API key for diagnostic reporting."""
    if not key:
        return "<NOT SET>"
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}...{key[-4:]}"


class TestEnvironmentAndConfiguration(unittest.TestCase):
    """Smoke test suite verifying Python runtime, configuration, and dependencies."""

    def test_python_version(self) -> None:
        """Verifies that the runtime environment satisfies Python >= 3.11."""
        version_info = sys.version_info
        self.assertGreaterEqual(
            version_info[:2],
            (3, 11),
            f"Python >= 3.11 required; currently running {sys.version}",
        )

    def test_settings_loading(self) -> None:
        """Validates that Pydantic BaseSettings loads environment variables and defaults."""
        app_settings = get_settings()
        self.assertIsInstance(app_settings, Settings)

        # Validate mandatory defaults and types
        self.assertEqual(app_settings.campus_name, "Apex Institute of Technology")
        self.assertEqual(app_settings.retrieval_timeout_seconds, 1.5)
        self.assertEqual(app_settings.total_pipeline_timeout_seconds, 120.0)
        self.assertEqual(app_settings.groq_request_timeout_seconds, 30.0)
        self.assertEqual(app_settings.sqlite_db_path, "data/edurag.db")
        self.assertEqual(app_settings.chroma_db_path, "data/chroma_db")
        self.assertEqual(app_settings.max_tool_call_budget, 2)
        self.assertEqual(app_settings.max_llm_call_budget, 3)
        self.assertEqual(app_settings.daily_student_quota, 10)

        # Validate timeout relationship (total timeout >= retrieval timeout)
        self.assertGreater(
            app_settings.total_pipeline_timeout_seconds,
            app_settings.retrieval_timeout_seconds,
            "Total pipeline timeout must be greater than retrieval timeout",
        )

    def test_settings_path_resolvers_and_directory_provisioner(self) -> None:
        """Verifies root-anchored path resolvers and proactive directory provisioning."""
        app_settings = get_settings()

        # Check that resolved properties are absolute paths anchored to PROJECT_ROOT
        self.assertTrue(app_settings.resolved_sqlite_db_path.is_absolute())
        self.assertEqual(app_settings.resolved_sqlite_db_path, PROJECT_ROOT / "data" / "edurag.db")

        self.assertTrue(app_settings.resolved_chroma_db_path.is_absolute())
        self.assertEqual(app_settings.resolved_chroma_db_path, PROJECT_ROOT / "data" / "chroma_db")

        self.assertTrue(app_settings.resolved_embedding_cache_db_path.is_absolute())
        self.assertEqual(app_settings.resolved_embedding_cache_db_path, PROJECT_ROOT / "data" / "embedding_cache.db")

        self.assertTrue(app_settings.resolved_bm25_index_path.is_absolute())
        self.assertEqual(app_settings.resolved_bm25_index_path, PROJECT_ROOT / "data" / "indices" / "bm25_academic_index.joblib")

        # Verify resolve_path helper
        resolved_custom = app_settings.resolve_path("data/custom.db")
        self.assertTrue(resolved_custom.is_absolute())
        self.assertEqual(resolved_custom, PROJECT_ROOT / "data" / "custom.db")

        # Verify ensure_directories created required directories
        self.assertTrue(app_settings.resolved_sqlite_db_path.parent.exists())
        self.assertTrue(app_settings.resolved_chroma_db_path.exists())
        self.assertTrue(app_settings.resolved_bm25_index_path.parent.exists())

    def test_chromadb_initialization(self) -> None:
        """Tests ChromaDB client initialization, heartbeat, and collection lifecycle."""
        client = chromadb.PersistentClient(path=settings.chroma_db_path)
        
        # Verify client responsiveness via heartbeat
        heartbeat = client.heartbeat()
        self.assertIsInstance(heartbeat, int)
        self.assertGreater(heartbeat, 0)

        # Verify collection creation, document insertion/retrieval, and cleanup
        test_col_name = "edurag-smoke-test-probe"
        test_collection = client.get_or_create_collection(name=test_col_name)
        self.assertIsNotNone(test_collection)

        test_collection.add(
            ids=["probe_1"],
            documents=["EduRAG environment test probe"],
            metadatas=[{"type": "smoke_test"}],
        )
        retrieved = test_collection.get(ids=["probe_1"])
        self.assertEqual(retrieved["ids"], ["probe_1"])

        # Clean up probe collection to preserve pristine state
        client.delete_collection(name=test_col_name)

    def test_api_keys_availability(self) -> None:
        """Verifies that Groq and Gemini API keys are configured and non-empty."""
        groq_key = settings.groq_api_key or os.getenv("GROQ_API_KEY")
        gemini_key = settings.gemini_api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

        self.assertIsNotNone(
            groq_key,
            "GROQ_API_KEY is not configured. Please set GROQ_API_KEY in .env",
        )
        self.assertTrue(
            bool(groq_key and groq_key.strip() and groq_key != "your_groq_api_key_here"),
            "GROQ_API_KEY must not be empty or placeholder",
        )

        self.assertIsNotNone(
            gemini_key,
            "GEMINI_API_KEY is not configured. Please set GEMINI_API_KEY in .env",
        )
        self.assertTrue(
            bool(gemini_key and gemini_key.strip() and gemini_key != "your_gemini_api_key_here"),
            "GEMINI_API_KEY must not be empty or placeholder",
        )

    def test_directory_scaffolding(self) -> None:
        """Verifies that all architectural package and data directories exist."""
        required_dirs = [
            PROJECT_ROOT / "src",
            PROJECT_ROOT / "src" / "config",
            PROJECT_ROOT / "src" / "storage",
            PROJECT_ROOT / "src" / "ingestion",
            PROJECT_ROOT / "src" / "preprocessing",
            PROJECT_ROOT / "src" / "retrieval",
            PROJECT_ROOT / "src" / "generation",
            PROJECT_ROOT / "src" / "orchestration",
            PROJECT_ROOT / "src" / "api",
            PROJECT_ROOT / "data" / "indices",
            PROJECT_ROOT / "data" / "SRKR_complete_dataset",
            PROJECT_ROOT / "tests",
            PROJECT_ROOT / "reports",
        ]

        for d in required_dirs:
            self.assertTrue(d.exists(), f"Required directory does not exist: {d}")
            self.assertTrue(d.is_dir(), f"Path is not a directory: {d}")

        # Check __init__.py in all package directories
        package_dirs = [
            PROJECT_ROOT / "src",
            PROJECT_ROOT / "src" / "config",
            PROJECT_ROOT / "src" / "storage",
            PROJECT_ROOT / "src" / "ingestion",
            PROJECT_ROOT / "src" / "preprocessing",
            PROJECT_ROOT / "src" / "retrieval",
            PROJECT_ROOT / "src" / "generation",
            PROJECT_ROOT / "src" / "orchestration",
            PROJECT_ROOT / "src" / "api",
            PROJECT_ROOT / "tests",
        ]
        for p in package_dirs:
            init_file = p / "__init__.py"
            self.assertTrue(init_file.exists(), f"Missing __init__.py in package: {p}")

    def test_required_dependencies_importable(self) -> None:
        """Smoke test verifying all core third-party dependencies from requirements.txt can be imported."""
        modules_to_test = [
            ("groq", "groq"),
            ("google.genai", "google-genai"),
            ("chromadb", "chromadb"),
            ("rank_bm25", "rank-bm25"),
            ("sqlite3", "sqlite3 (stdlib)"),
            ("pydantic", "pydantic"),
            ("pydantic_settings", "pydantic-settings"),
            ("pdfplumber", "pdfplumber"),
            ("pypdf", "pypdf"),
            ("docx", "python-docx"),
            ("pandas", "pandas"),
            ("rich", "rich"),
            ("fastapi", "fastapi"),
            ("uvicorn", "uvicorn"),
            ("sse_starlette", "sse-starlette"),
            ("jinja2", "jinja2"),
            ("joblib", "joblib"),
            ("streamlit", "streamlit"),
            ("dotenv", "python-dotenv"),
        ]
        for module_name, pkg_label in modules_to_test:
            try:
                __import__(module_name)
            except ImportError as exc:
                self.fail(f"Failed to import required dependency '{pkg_label}': {exc}")


def run_smoke_test_cli() -> bool:
    """Runs the smoke test suite and displays a clean, structured verification report."""
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    console = Console()

    console.print(
        Panel.fit(
            "[bold cyan]EduRAG Slice 0: Environment, Configuration & Scaffolding Verification[/bold cyan]\n"
            "[dim]Master System Architecture & Engineering Specification[/dim]",
            border_style="cyan",
        )
    )

    table = Table(title="System & Environment Health Check", show_header=True, header_style="bold magenta")
    table.add_column("Component / Check", style="dim", min_width=32)
    table.add_column("Configured Value / State", min_width=36)
    table.add_column("Status", justify="center", min_width=10)

    # 1. Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 11)
    table.add_row("Python Version (>= 3.11)", f"Python {py_ver}", "[green]PASS[/green]" if py_ok else "[red]FAIL[/red]")

    # 2. Settings
    try:
        cfg = get_settings()
        table.add_row("Settings Config", f"Campus: {cfg.campus_name}", "[green]PASS[/green]")
        table.add_row(
            "SLAs & Timeouts",
            f"Retrieval: {cfg.retrieval_timeout_seconds}s | Pipeline: {cfg.total_pipeline_timeout_seconds}s",
            "[green]PASS[/green]",
        )
        table.add_row(
            "Database & Vector Paths",
            f"SQLite: {cfg.sqlite_db_path} | Chroma: {cfg.chroma_db_path}",
            "[green]PASS[/green]",
        )
    except Exception as exc:
        table.add_row("Settings Config", f"Error: {exc}", "[red]FAIL[/red]")

    # 3. ChromaDB
    try:
        client = chromadb.PersistentClient(path=settings.chroma_db_path)
        hb = client.heartbeat()
        table.add_row("ChromaDB Vector Store", f"Initialized (Heartbeat: {hb})", "[green]PASS[/green]")
    except Exception as exc:
        table.add_row("ChromaDB Vector Store", f"Error: {exc}", "[red]FAIL[/red]")

    # 4. API Keys
    groq_k = settings.groq_api_key or os.getenv("GROQ_API_KEY")
    gemini_k = settings.gemini_api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

    groq_ok = bool(groq_k and groq_k.strip() and groq_k != "your_groq_api_key_here")
    gemini_ok = bool(gemini_k and gemini_k.strip() and gemini_k != "your_gemini_api_key_here")

    table.add_row("Groq API Key (Llama 3.3 70B)", mask_key(groq_k), "[green]PASS[/green]" if groq_ok else "[red]FAIL[/red]")
    table.add_row("Gemini API Key (3072-dim Vectors)", mask_key(gemini_k), "[green]PASS[/green]" if gemini_ok else "[red]FAIL[/red]")

    # 5. Scaffolding
    package_dirs = [
        "src/config", "src/storage", "src/ingestion", "src/preprocessing",
        "src/retrieval", "src/generation", "src/orchestration", "src/api", "tests"
    ]
    all_dirs_ok = all((PROJECT_ROOT / d / "__init__.py").exists() for d in package_dirs)
    table.add_row("Directory Scaffolding & Packages", f"{len(package_dirs)} packages with __init__.py", "[green]PASS[/green]" if all_dirs_ok else "[red]FAIL[/red]")

    console.print(table)

    # Run unittest suite
    suite = unittest.TestLoader().loadTestsFromTestCase(TestEnvironmentAndConfiguration)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    if result.wasSuccessful():
        console.print(
            Panel(
                "[bold green]CLEAN PASSING VERIFICATION STATUS: All 6 Slice 0 smoke tests passed successfully.[/bold green]\n"
                "[dim]Environment, configuration settings, ChromaDB persistence, API keys, and directory scaffolding are ready.[/dim]",
                title="[bold green]STATUS: VERIFIED[/bold green]",
                border_style="green",
            )
        )
        return True
    else:
        console.print(
            Panel(
                f"[bold red]VERIFICATION FAILED: {len(result.failures)} failures, {len(result.errors)} errors.[/bold red]",
                title="[bold red]STATUS: FAILED[/bold red]",
                border_style="red",
            )
        )
        return False


if __name__ == "__main__":
    success = run_smoke_test_cli()
    sys.exit(0 if success else 1)
