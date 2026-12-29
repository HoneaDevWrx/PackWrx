"""PySide6 modern wizard windows (InstallerWizard and UninstallerWizard)."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from packwrx.engine.args import RuntimeArgs
from packwrx.engine.elevation import is_elevated, relaunch_elevated, requires_elevation, write_handoff_state
from packwrx.engine.existing import detect_existing_installations
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine, UninstallEngine
from packwrx.engine.os_integration import default_install_dir
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import RuntimeCredentials
from packwrx.engine.security import make_staging_dir, redact_secrets, resolve_bundle_file
from packwrx.schema.manifest import PackWrxManifest
from packwrx.themes.presets import ResolvedTheme, resolve_theme
from packwrx.themes.stylesheet import build_stylesheet
from packwrx.ui.assets import load_window_icon
from packwrx.ui.style import apply_packwrx_style
from packwrx.ui.pages import (
    CustomJsonPage,
    DependenciesPage,
    FinishPage,
    InstallingPage,
    LicensePage,
    OnlineAuthPage,
    OptionsPage,
    UninstallConfirmPage,
    WelcomePage,
)
from packwrx.ui.widgets import FramelessTitleBar, StepSidebar


class _InstallWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, engine: InstallEngine, ctx: InstallContext) -> None:
        super().__init__()
        self._engine = engine
        self._ctx = ctx

    def run(self) -> None:
        self._ctx.log_callback = lambda msg: self.log.emit(msg)
        self._ctx.progress_callback = lambda pct, msg: self.progress.emit(pct, msg)
        try:
            receipt = self._engine.run_install(self._ctx, launch_after=False)
            self.finished_ok.emit(receipt)
        except Exception as exc:
            secrets_list = list(self._engine.manifest.online.auth.secret_values())
            if isinstance(self._ctx.remote_credentials, RuntimeCredentials):
                secrets_list.extend(self._ctx.remote_credentials.secret_values())
            self.failed.emit(redact_secrets(str(exc), secrets_list))


class _UninstallWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    finished_ok = Signal()
    failed = Signal(str)

    def __init__(self, engine: UninstallEngine, ctx: InstallContext) -> None:
        super().__init__()
        self._engine = engine
        self._ctx = ctx

    def run(self) -> None:
        self._ctx.log_callback = lambda msg: self.log.emit(msg)
        self._ctx.progress_callback = lambda pct, msg: self.progress.emit(pct, msg)
        try:
            self._engine.run_uninstall(self._ctx)
            self.finished_ok.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class InstallerWizard(QWidget):
    """Frameless modern multi-step installer wizard window."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        bundle_dir: Path,
        runtime_args: RuntimeArgs,
        resume_state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.manifest = (
            manifest.model_copy(
                update={"app": manifest.app.model_copy(update={"version": runtime_args.app_version})}
            )
            if runtime_args.app_version
            else manifest
        )
        self.bundle_dir = bundle_dir
        self.runtime_args = runtime_args
        self._resume_state = resume_state
        self.theme: ResolvedTheme = resolve_theme(manifest.theme)
        self.engine = InstallEngine(manifest, bundle_dir)
        self.icon_path = resolve_bundle_file(bundle_dir, manifest.branding.icon)
        self.logo_path = resolve_bundle_file(bundle_dir, manifest.branding.logo) or self.icon_path
        self.sidebar_banner_path = resolve_bundle_file(bundle_dir, manifest.branding.sidebar_banner)
        self.hero_banner_path = resolve_bundle_file(bundle_dir, manifest.branding.hero_banner)

        self._worker: _InstallWorker | None = None
        self._receipt: InstallReceipt | None = None
        self._install_failed = False
        self._launch_result_file: str | None = (
            str(resume_state.get("launch_result_file"))
            if isinstance(resume_state, dict) and resume_state.get("launch_result_file")
            else None
        )

        self.setWindowTitle(f"{manifest.app.effective_display_name} Setup")
        self.setWindowIcon(load_window_icon(self.icon_path))
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(860, 610)
        self.setMinimumSize(820, 560)

        self._build_ui()
        apply_packwrx_style(self, self.theme)
        self.setStyleSheet(build_stylesheet(self.theme))
        self._update_nav_buttons()

        if self._resume_state is not None:
            QTimer.singleShot(50, self._resume_elevated_install)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._frame = QFrame()
        self._frame.setObjectName("WizardFrame")
        frame_lay = QVBoxLayout(self._frame)
        frame_lay.setContentsMargins(0, 0, 0, 0)
        frame_lay.setSpacing(0)

        self.title_bar = FramelessTitleBar(
            f"{self.manifest.app.effective_display_name} Installer",
            self.icon_path,
            self,
        )
        frame_lay.addWidget(self.title_bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._pages: list[tuple[str, QWidget]] = []
        self._custom_pages: list[CustomJsonPage] = []

        platform_name = "windows" if os.name == "nt" else "linux"
        initial_scope = self.runtime_args.scope or self.manifest.install.scope
        initial_dir = (
            Path(self.runtime_args.install_dir)
            if self.runtime_args.install_dir
            else default_install_dir(self.manifest, platform_name, scope=initial_scope)
        )
        detect_existing = (
            self.manifest.install.detect_existing_install
            if self.runtime_args.detect_existing is None
            else self.runtime_args.detect_existing
        )
        initial_existing = (
            detect_existing_installations(self.manifest, target_dir=initial_dir, platform_name=platform_name)
            if detect_existing
            else []
        )

        # Build step pages
        self.welcome_page = WelcomePage(
            self.manifest,
            self.theme,
            self.logo_path,
            self.hero_banner_path,
            existing_installations=initial_existing,
        )
        self._pages.append(("Welcome", self.welcome_page))

        self.license_page: LicensePage | None = None
        license_file = resolve_bundle_file(self.bundle_dir, self.manifest.app.license_file)
        if license_file:
            self.license_page = LicensePage(self.manifest, license_file.read_text(encoding="utf-8", errors="replace"))
            self.license_page.accept_checkbox.toggled.connect(self._update_nav_buttons)
            self._pages.append(("License", self.license_page))

        preview_ctx = InstallContext(
            manifest=self.manifest,
            bundle_dir=self.bundle_dir,
            install_dir=initial_dir,
            platform=platform_name,
            scope=initial_scope,
        )

        self.deps_page: DependenciesPage | None = None
        has_deps = any(d.platform in ("all", platform_name) for d in self.manifest.dependencies)
        if has_deps:
            self.deps_page = DependenciesPage(
                self.manifest,
                self.theme,
                lambda: self.engine.check_dependencies(preview_ctx),
            )
            self._pages.append(("Dependencies", self.deps_page))

        self.online_auth_page: OnlineAuthPage | None = None
        if self.manifest.online.enabled and (
            self.manifest.online.auth.require_user_prompt
            or self.manifest.online.allow_user_connection_override
        ):
            self.online_auth_page = OnlineAuthPage(self.manifest, self.theme)
            self.online_auth_page.auth_ready_changed.connect(self._update_nav_buttons)
            self._pages.append(("Authentication", self.online_auth_page))

        self._add_custom_pages_at("before_options")

        self.options_page = OptionsPage(
            self.manifest,
            self.theme,
            initial_dir,
            initial_scope=initial_scope,
            default_desktop=self.runtime_args.desktop_shortcut,
            default_path=self.runtime_args.add_to_path,
            default_auto_update=self.runtime_args.enable_auto_update,
            default_replace=self.runtime_args.replace_existing,
            detect_existing=detect_existing,
        )
        self.options_page.requirements_changed.connect(self._update_nav_buttons)
        self.options_page.scope_changed.connect(lambda _: self._update_nav_buttons())
        self._pages.append(("Options", self.options_page))

        self._add_custom_pages_at("after_options")
        self._add_custom_pages_at("before_install")

        # Hook-generated python custom QWidget pages
        for idx, widget in enumerate(self.engine.hooks.build_custom_pages(preview_ctx) or []):
            if isinstance(widget, QWidget):
                title = getattr(widget, "page_title", f"Step {idx + 1}")
                self._pages.append((str(title), widget))

        self.installing_page = InstallingPage(
            f"Installing {self.manifest.app.name}",
            "Downloading / extracting application files and applying system integration...",
        )
        self._pages.append(("Installing", self.installing_page))

        self.finish_page = FinishPage(self.manifest, self.theme, self.logo_path)
        self._pages.append(("Complete", self.finish_page))

        self.sidebar = StepSidebar(
            self.manifest,
            self.theme,
            self.logo_path,
            self.sidebar_banner_path,
            [title for title, _ in self._pages],
        )
        body.addWidget(self.sidebar)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        stage = QFrame()
        stage.setObjectName("ContentStage")
        stage_lay = QVBoxLayout(stage)
        stage_lay.setContentsMargins(26, 20, 26, 16)

        self.stack = QStackedWidget()
        for _, pg in self._pages:
            self.stack.addWidget(pg)
        stage_lay.addWidget(self.stack, 1)
        right_col.addWidget(stage, 1)

        footer = QFrame()
        footer.setObjectName("ActionFooter")
        footer.setFixedHeight(62)
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(26, 10, 26, 10)
        f_lay.setSpacing(10)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("SecondaryButton")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.close)
        f_lay.addWidget(self.cancel_btn)

        f_lay.addStretch(1)

        self.back_btn = QPushButton("← Back")
        self.back_btn.setObjectName("SecondaryButton")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.clicked.connect(self._go_back)
        f_lay.addWidget(self.back_btn)

        self.next_btn = QPushButton("Next →")
        self.next_btn.setObjectName("PrimaryButton")
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_btn.clicked.connect(self._go_next)
        f_lay.addWidget(self.next_btn)

        right_col.addWidget(footer)
        body.addLayout(right_col, 1)
        frame_lay.addLayout(body, 1)
        outer.addWidget(self._frame)

    def _add_custom_pages_at(self, position: str) -> None:
        for cp in self.manifest.custom_pages:
            if cp.position != position:
                continue
            page_widget = CustomJsonPage(cp, self.theme)
            self._custom_pages.append(page_widget)
            self._pages.append((cp.title, page_widget))

    def _current_page(self) -> QWidget:
        return self.stack.currentWidget()

    def _go_back(self) -> None:
        idx = self.stack.currentIndex()
        if idx > 0 and self._current_page() not in (self.installing_page, self.finish_page):
            self.stack.setCurrentIndex(idx - 1)
            self._update_nav_buttons()

    def _go_next(self) -> None:
        cur = self._current_page()
        if cur is self.finish_page:
            if (
                not self._install_failed
                and self.finish_page.launch_cb is not None
                and self.finish_page.launch_cb.isChecked()
                and self._receipt is not None
            ):
                main_exe = Path(self._receipt.installDir) / self._receipt.mainExecutable
                if main_exe.is_file():
                    if self._launch_result_file:
                        try:
                            Path(self._launch_result_file).write_text(
                                json.dumps(
                                    {
                                        "exe": str(main_exe),
                                        "args": list(self.manifest.install.launch_after_install.args),
                                        "installDir": str(self._receipt.installDir),
                                    }
                                ),
                                encoding="utf-8",
                            )
                        except OSError:
                            pass
                        else:
                            if os.name != "nt":
                                try:
                                    os.chmod(self._launch_result_file, 0o644)
                                except OSError:
                                    pass
                    elif not (os.name != "nt" and is_elevated()):
                        self.engine.launch_installed_app(
                            main_exe,
                            self.manifest.install.launch_after_install.args,
                            InstallContext(self.manifest, self.bundle_dir, Path(self._receipt.installDir)),
                        )
            self.close()
            return

        idx = self.stack.currentIndex()
        if idx + 1 >= self.stack.count():
            return

        nxt = self.stack.widget(idx + 1)
        if nxt is self.installing_page:
            if not self._prepare_and_start_install():
                return
        else:
            self.stack.setCurrentIndex(idx + 1)
            self._update_nav_buttons()

    def _update_nav_buttons(self) -> None:
        idx = self.stack.currentIndex()
        cur = self._current_page()
        self.sidebar.set_active_step(idx)

        if cur is self.installing_page:
            self.back_btn.setVisible(False)
            self.next_btn.setVisible(True)
            self.next_btn.setEnabled(False)
            self.next_btn.setText("Installing...")
            self.cancel_btn.setEnabled(False)
            return

        if cur is self.finish_page:
            self.back_btn.setVisible(False)
            self.cancel_btn.setVisible(False)
            self.next_btn.setVisible(True)
            self.next_btn.setEnabled(True)
            self.next_btn.setText("Finish")
            return

        self.cancel_btn.setVisible(True)
        self.cancel_btn.setEnabled(True)
        self.back_btn.setVisible(idx > 0)
        self.back_btn.setEnabled(idx > 0)
        self.next_btn.setVisible(True)

        next_widget = self.stack.widget(idx + 1) if idx + 1 < self.stack.count() else None
        if next_widget is self.installing_page:
            self.next_btn.setText(
                "Remove Old & Install" if self.options_page.has_existing_install() else "Install"
            )
        else:
            self.next_btn.setText("Next →")

        can_next = True
        if cur is self.license_page and self.license_page is not None:
            can_next = self.license_page.accept_checkbox.isChecked()
        elif cur is self.deps_page and self.deps_page is not None:
            can_next = self.deps_page.can_proceed()
        elif cur is self.online_auth_page and self.online_auth_page is not None:
            can_next = self.online_auth_page.can_proceed()
        elif cur is self.options_page:
            can_next = self.options_page.can_proceed()
        self.next_btn.setEnabled(can_next)

    def _prepare_and_start_install(self) -> bool:
        custom_values: dict[str, Any] = {}
        for cp in self._custom_pages:
            custom_values.update(cp.collect_values())

        chosen_scope = self.options_page.selected_scope()
        install_dir = Path(
            self.options_page.dir_input.text().strip()
            or str(default_install_dir(self.manifest, scope=chosen_scope))
        )
        existing_list = self.options_page.existing_installations()
        existing_scope = (
            "machine"
            if any(ex.scope == "machine" for ex in existing_list)
            else (existing_list[0].scope if existing_list else None)
        )

        remote_creds: RuntimeCredentials | None = None
        persist_creds = self.manifest.online.auth.persist_prompted_credentials
        if self.online_auth_page is not None:
            self.engine.manifest.online = self.online_auth_page.effective_online_config()
            remote_creds = self.online_auth_page.collect_credentials()
            persist_creds = self.online_auth_page.persist_credentials()

        selected_comps = self.options_page.selected_components()
        add_to_path = bool(self.options_page.path_cb and self.options_page.path_cb.isChecked())
        desktop_sc = bool(self.options_page.desktop_cb and self.options_page.desktop_cb.isChecked())
        auto_upd = self.options_page.auto_update_enabled()
        replace_ok = self.options_page.replace_confirmed()

        cancel_codes = (1223,) if os.name == "nt" else (1223, 126, 127)
        if chosen_scope == "user" and existing_scope == "machine" and not is_elevated():
            # [P1-5] Elevate ONLY the machine-scope uninstall, then run the user-scope install unelevated.
            for ex in existing_list:
                if ex.scope != "machine":
                    continue
                try:
                    rc = relaunch_elevated(
                        ["--uninstall", "--silent", "--dir", str(ex.install_dir)],
                        gui_mode=True,
                        silent=True,
                    )
                except Exception as exc:
                    QMessageBox.critical(self, "Administrator Privileges Required", str(exc))
                    return False
                if rc in cancel_codes:
                    return False
                if rc != 0:
                    QMessageBox.critical(
                        self,
                        "Elevated Removal Failed",
                        f"Could not remove previous machine-scope installation (exit code {rc}).",
                    )
                    return False
            existing_list = [ex for ex in existing_list if ex.scope != "machine"]
            existing_scope = existing_list[0].scope if existing_list else None

        if requires_elevation(self.manifest, chosen_scope, install_dir, existing_scope) and not is_elevated():
            import tempfile

            online_cfg = self.engine.manifest.online
            launch_dir = make_staging_dir(Path(tempfile.gettempdir()), prefix="packwrx-launch-")
            if os.name != "nt":
                os.chmod(launch_dir, 0o755)
            launch_result_path = launch_dir / "launch.json"
            state_payload = {
                "install_dir": str(install_dir),
                "scope": chosen_scope,
                "selected_components": sorted(selected_comps),
                "custom_values": custom_values,
                "add_to_path": add_to_path,
                "create_desktop_shortcut": desktop_sc,
                "enable_auto_update": auto_upd,
                "replace_existing_confirmed": replace_ok,
                "persist_remote_credentials": persist_creds,
                "remote_credentials": remote_creds.to_dict() if remote_creds else None,
                "launch_result_file": str(launch_result_path),
                "online_override": {
                    "url": online_cfg.url,
                    "host": online_cfg.host,
                    "azure_endpoint": online_cfg.azure_endpoint,
                    "aws_endpoint_url": online_cfg.aws_endpoint_url,
                    "aws_bucket": online_cfg.aws_bucket,
                },
            }
            try:
                handoff_file = write_handoff_state(state_payload, self.manifest.app.id)
            except Exception as exc:
                shutil.rmtree(launch_dir, ignore_errors=True)
                QMessageBox.critical(self, "Administrator Privileges Required", str(exc))
                return False

            def _restore_window() -> None:
                self.show()
                self.raise_()
                self.activateWindow()
                QApplication.processEvents()

            self.hide()
            QApplication.processEvents()
            try:
                rc = relaunch_elevated(["--resume-state", str(handoff_file)], gui_mode=True)
            except Exception as exc:
                handoff_file.unlink(missing_ok=True)
                shutil.rmtree(launch_dir, ignore_errors=True)
                _restore_window()
                QMessageBox.critical(self, "Administrator Privileges Required", str(exc))
                return False

            if rc in cancel_codes:
                handoff_file.unlink(missing_ok=True)
                shutil.rmtree(launch_dir, ignore_errors=True)
                _restore_window()
                return False
            if rc == 0:
                if launch_result_path.is_file():
                    try:
                        req = json.loads(launch_result_path.read_text(encoding="utf-8"))
                        exe_p = Path(str(req.get("exe") or ""))
                        dir_p = Path(str(req.get("installDir") or exe_p.parent))
                        launch_args = [str(a) for a in (req.get("args") or [])]
                        if exe_p.is_file():
                            self.engine.launch_installed_app(
                                exe_p,
                                launch_args,
                                InstallContext(self.manifest, self.bundle_dir, dir_p),
                            )
                    except (OSError, ValueError):
                        pass
                shutil.rmtree(launch_dir, ignore_errors=True)
                self.close()
                return False
            handoff_file.unlink(missing_ok=True)
            shutil.rmtree(launch_dir, ignore_errors=True)
            _restore_window()
            QMessageBox.critical(self, "Elevated Setup Failed", f"Elevated installer exited with code {rc}.")
            return False

        inst_idx = self.stack.indexOf(self.installing_page)
        self.stack.setCurrentIndex(inst_idx)
        self._update_nav_buttons()

        ctx = InstallContext(
            manifest=self.engine.manifest,
            bundle_dir=self.bundle_dir,
            install_dir=install_dir,
            selected_components=selected_comps,
            custom_values=custom_values,
            is_silent=False,
            is_autoupdate=self.runtime_args.autoupdate,
            add_to_path=add_to_path,
            create_desktop_shortcut=desktop_sc,
            platform="windows" if os.name == "nt" else "linux",
            scope=chosen_scope,
            enable_auto_update=auto_upd,
            replace_existing_confirmed=replace_ok,
            existing_installations=existing_list,
            remote_credentials=remote_creds,
            persist_remote_credentials=persist_creds,
        )
        self._launch_install_worker(ctx)
        return True

    def _resume_elevated_install(self) -> None:
        st = self._resume_state or {}
        self._resume_state = None
        inst_idx = self.stack.indexOf(self.installing_page)
        self.stack.setCurrentIndex(inst_idx)
        self._update_nav_buttons()

        override = st.get("online_override")
        if isinstance(override, dict):
            for fld in ("url", "host", "azure_endpoint", "aws_endpoint_url", "aws_bucket"):
                if fld in override:
                    setattr(self.engine.manifest.online, fld, override[fld])

        raw_creds = st.get("remote_credentials")
        creds = RuntimeCredentials.from_dict(raw_creds) if isinstance(raw_creds, dict) else None
        ctx = InstallContext(
            manifest=self.engine.manifest,
            bundle_dir=self.bundle_dir,
            install_dir=Path(str(st.get("install_dir") or default_install_dir(self.manifest, scope=st.get("scope")))),
            selected_components=set(st.get("selected_components") or []),
            custom_values=dict(st.get("custom_values") or {}),
            is_silent=False,
            is_autoupdate=self.runtime_args.autoupdate,
            add_to_path=bool(st.get("add_to_path", False)),
            create_desktop_shortcut=bool(st.get("create_desktop_shortcut", False)),
            platform="windows" if os.name == "nt" else "linux",
            scope=str(st.get("scope") or self.manifest.install.scope),
            enable_auto_update=bool(st.get("enable_auto_update", False)),
            replace_existing_confirmed=bool(st.get("replace_existing_confirmed", True)),
            remote_credentials=creds,
            persist_remote_credentials=bool(st.get("persist_remote_credentials", True)),
        )
        self._launch_install_worker(ctx)

    def _launch_install_worker(self, ctx: InstallContext) -> None:
        self._worker = _InstallWorker(self.engine, ctx)
        self._worker.progress.connect(self.installing_page.set_progress)
        self._worker.log.connect(self.installing_page.append_log)
        self._worker.finished_ok.connect(self._on_install_success)
        self._worker.failed.connect(self._on_install_failed)
        self._worker.start()

    def _on_install_success(self, receipt: InstallReceipt) -> None:
        self._receipt = receipt
        self._install_failed = False
        self.finish_page.set_installed_version(receipt.version)
        self.finish_page.result_note.setText(f"Installed to: {receipt.installDir} ({receipt.scope} scope)")
        if (
            os.name != "nt"
            and is_elevated()
            and not self._launch_result_file
            and self.finish_page.launch_cb is not None
        ):
            self.finish_page.launch_cb.setChecked(False)
            self.finish_page.launch_cb.setVisible(False)
        finish_idx = self.stack.indexOf(self.finish_page)
        self.stack.setCurrentIndex(finish_idx)
        self._update_nav_buttons()

    def _on_install_failed(self, error_text: str) -> None:
        self._install_failed = True
        self.installing_page.append_log(f"ERROR: {error_text}")
        self.installing_page.status_label.setText(f"Installation failed: {error_text}")
        self.cancel_btn.setEnabled(True)
        QMessageBox.critical(self, "Installation Failed", error_text)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._worker is not None and self._worker.isRunning():
            event.ignore()
            return
        if (
            self.online_auth_page is not None
            and self.online_auth_page._test_worker is not None
            and self.online_auth_page._test_worker.isRunning()
        ):
            self.online_auth_page._test_worker.quit()
            if not self.online_auth_page._test_worker.wait(500):
                event.ignore()
                return
        super().closeEvent(event)


class UninstallerWizard(QWidget):
    """Frameless modern GUI uninstaller wizard."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        bundle_dir: Path,
        install_dir: Path,
        auto_start: bool = False,
    ) -> None:
        super().__init__()
        self.manifest = manifest
        self.bundle_dir = bundle_dir
        self.install_dir = install_dir
        self.theme: ResolvedTheme = resolve_theme(manifest.theme)
        self.engine = UninstallEngine(manifest, bundle_dir, install_dir)
        self.icon_path = resolve_bundle_file(bundle_dir, manifest.branding.icon)
        self.logo_path = resolve_bundle_file(bundle_dir, manifest.branding.logo) or self.icon_path
        self._worker: _UninstallWorker | None = None

        self.setWindowTitle(f"Uninstall {manifest.app.effective_display_name}")
        self.setWindowIcon(load_window_icon(self.icon_path))
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(760, 480)

        self._build_ui()
        apply_packwrx_style(self, self.theme)
        self.setStyleSheet(build_stylesheet(self.theme))
        if auto_start:
            QTimer.singleShot(0, self._on_action)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        frame = QFrame()
        frame.setObjectName("WizardFrame")
        f_lay = QVBoxLayout(frame)
        f_lay.setContentsMargins(0, 0, 0, 0)
        f_lay.setSpacing(0)

        f_lay.addWidget(
            FramelessTitleBar(f"Uninstall {self.manifest.app.effective_display_name}", self.icon_path, self)
        )

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.sidebar = StepSidebar(
            self.manifest,
            self.theme,
            self.logo_path,
            None,
            ["Confirm", "Removing", "Complete"],
            section_title="UNINSTALL",
        )
        body.addWidget(self.sidebar)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        stage = QFrame()
        stage.setObjectName("ContentStage")
        s_lay = QVBoxLayout(stage)
        s_lay.setContentsMargins(26, 22, 26, 18)

        self.stack = QStackedWidget()
        self.confirm_page = UninstallConfirmPage(self.manifest, self.theme, self.install_dir, self.logo_path)
        self.progress_page = InstallingPage(
            f"Uninstalling {self.manifest.app.name}",
            "Stopping processes, removing files, and cleaning up integration...",
        )
        self.done_page = InstallingPage(
            f"{self.manifest.app.name} Removed",
            "All tracked files, shortcuts, and settings have been cleanly removed.",
        )
        self.done_page.set_progress(100, "Uninstall complete.")

        self.stack.addWidget(self.confirm_page)
        self.stack.addWidget(self.progress_page)
        self.stack.addWidget(self.done_page)
        s_lay.addWidget(self.stack, 1)
        right_col.addWidget(stage, 1)

        footer = QFrame()
        footer.setObjectName("ActionFooter")
        footer.setFixedHeight(62)
        foot_lay = QHBoxLayout(footer)
        foot_lay.setContentsMargins(26, 10, 26, 10)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("SecondaryButton")
        self.cancel_btn.clicked.connect(self.close)
        foot_lay.addWidget(self.cancel_btn)
        foot_lay.addStretch(1)
        self.action_btn = QPushButton("Uninstall")
        self.action_btn.setObjectName("DangerButton")
        self.action_btn.clicked.connect(self._on_action)
        foot_lay.addWidget(self.action_btn)

        right_col.addWidget(footer)
        body.addLayout(right_col, 1)
        f_lay.addLayout(body, 1)
        outer.addWidget(frame)

    def _on_action(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 0:
            self.stack.setCurrentIndex(1)
            self.sidebar.set_active_step(1)
            self.cancel_btn.setEnabled(False)
            self.action_btn.setEnabled(False)
            self.action_btn.setText("Uninstalling...")
            ctx = InstallContext(
                manifest=self.manifest,
                bundle_dir=self.bundle_dir,
                install_dir=self.install_dir,
                platform="windows" if os.name == "nt" else "linux",
            )
            self._worker = _UninstallWorker(self.engine, ctx)
            self._worker.progress.connect(self.progress_page.set_progress)
            self._worker.log.connect(self.progress_page.append_log)
            self._worker.finished_ok.connect(self._on_done)
            self._worker.failed.connect(self._on_failed)
            self._worker.start()
        elif idx == 2:
            self.close()

    def _on_done(self) -> None:
        self.done_page.log_box.setPlainText(self.progress_page.log_box.toPlainText())
        self.stack.setCurrentIndex(2)
        self.sidebar.set_active_step(2)
        self.cancel_btn.setVisible(False)
        self.action_btn.setObjectName("PrimaryButton")
        self.action_btn.style().unpolish(self.action_btn)
        self.action_btn.style().polish(self.action_btn)
        self.action_btn.setText("Close")
        self.action_btn.setEnabled(True)

    def _on_failed(self, err: str) -> None:
        self.progress_page.append_log(f"ERROR: {err}")
        self.cancel_btn.setEnabled(True)
        QMessageBox.critical(self, "Uninstall Failed", err)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._worker is not None and self._worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)


def run_gui_installer(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    runtime_args: RuntimeArgs,
    resume_state: dict[str, Any] | None = None,
) -> int:
    """Launch the modern PySide6 installer wizard (or capture offscreen page screenshots)."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    wizard = InstallerWizard(manifest, bundle_dir, runtime_args, resume_state=resume_state)
    wizard.show()

    if runtime_args.capture_screenshots:
        out_dir = Path(runtime_args.capture_screenshots)
        out_dir.mkdir(parents=True, exist_ok=True)

        def capture_all() -> None:
            for idx in range(wizard.stack.count()):
                w = wizard.stack.widget(idx)
                wizard.stack.setCurrentIndex(idx)
                wizard._update_nav_buttons()
                app.processEvents()
                if w is not wizard.installing_page and w is not wizard.finish_page:
                    wizard.grab().save(str(out_dir / f"step_{idx + 1}_{wizard._pages[idx][0].lower().replace(' ', '_')}.png"))
            wizard.close()

        QTimer.singleShot(80, capture_all)

    return app.exec()


def run_gui_uninstaller(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    install_dir: Path,
    auto_start: bool = False,
) -> int:
    """Launch the modern PySide6 uninstaller wizard."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    wizard = UninstallerWizard(manifest, bundle_dir, install_dir, auto_start=auto_start)
    wizard.show()
    return app.exec()
