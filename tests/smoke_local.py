"""Exercise bootstrap, adoption and prompt generation in a disposable home."""
import subprocess

from test_install import Installer


def main():
    fixture = Installer()
    try:
        fixture.setUp()
        fixture.bootstrap_ui()
        document = subprocess.check_output([fixture.launcher, "--methodology"], cwd="/", env=fixture.env)
        assert document == (f"PROJECT_OS.md @ {fixture.sha}\n".encode()
                            + (fixture.kit / "PROJECT_OS.md").read_bytes())
        project = fixture.cwd
        fixture.git(project, "init", "-q")
        (project / ".env").write_text("SYNTHETIC=PRIVATE_TEST_VALUE_DO_NOT_PUBLISH\n")

        def launch(*args):
            subprocess.run([fixture.launcher, "--project", project, *args],
                           cwd="/", env=fixture.env, check=True, capture_output=True)

        launch("--configure", "--repo", "example/e2e")
        fixture.git(project, "check-ignore", ".project-os/config.json")
        launch("--adopt")
        prompts = project / ".project-os/prompts"
        adoption = next(prompts.glob("*.md")).read_text()
        assert fixture.sha in adoption and "No copies PROJECT_OS.md" in adoption
        assert "sin pin por proyecto" in adoption

        # Model an adopted project's own versioned instructions.
        (project / "AGENTS.md").write_text(
            (fixture.kit / "adapters/terminal-agent.md").read_text().rstrip("\n")
            + "\n\n## Notas técnicas del proyecto\n\nRegla técnica: ejecutar pruebas locales.\n")
        (project / ".gitignore").write_text(".project-os/\n.env\n")
        fixture.commit(project, "Adopt fixture")
        launch("--workflow", "implement", "--objective", "Ejecutar una tarea controlada")
        assert any(fixture.sha in text and "PRIVATE_TEST_VALUE_DO_NOT_PUBLISH" not in text
                   for text in (prompt.read_text() for prompt in prompts.glob("*.md")))
        assert not (project / "workflows").exists()
        assert fixture.git(project, "status", "--porcelain", "--untracked-files=all") == ""
        print("Bootstrap, adopción y generación de trabajo verificados en fixture.")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
