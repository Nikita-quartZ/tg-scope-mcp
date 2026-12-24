import AppKit

// The menu process owns one private pipe. Closing it also stops the Python service.
final class Launcher: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var item: NSStatusItem!
    private let status = NSMenuItem()
    private let show = NSMenuItem(title: "Открыть панель", action: #selector(openPanel), keyEquivalent: "o")
    private let restart = NSMenuItem(title: "Перезапустить службу", action: #selector(restartService), keyEquivalent: "")
    private var process: Process?
    private var control: FileHandle?
    private var restarting = false
    private var quitting = false
    private var lastOpen = Date.distantPast
    private var failure = "Служба остановлена"
    private let readyFile = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".local/share/tg-scope/live/panel.ready")

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        let icon = NSImage(systemSymbolName: "paperplane.fill", accessibilityDescription: "TG Scope")
        icon?.isTemplate = true
        item.button?.image = icon
        item.button?.toolTip = "TG Scope"
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self
        status.isEnabled = false
        show.target = self
        restart.target = self
        let quit = NSMenuItem(title: "Завершить TG Scope", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        quit.target = NSApp
        for entry in [status, .separator(), show, restart, .separator(), quit] {
            menu.addItem(entry)
        }
        item.menu = menu
        start()
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        let available = FileManager.default.fileExists(atPath: readyFile.path)
        let stopping = restarting || quitting
        let state = process == nil ? failure : (available ? "Служба работает" : "Запуск службы…")
        status.title = "TG Scope · " + (stopping ? "Остановка службы…" : state)
        show.isEnabled = !stopping && process != nil
        restart.title = process == nil ? "Запустить службу" : "Перезапустить службу"
        restart.isEnabled = !stopping
    }

    private func start() {
        guard process == nil, !quitting else { return }
        guard let path = Bundle.main.object(forInfoDictionaryKey: "TGScopeRoot") as? String else {
            failed("Собери TG Scope.app заново в папке проекта")
            return
        }
        let root = URL(fileURLWithPath: path, isDirectory: true)
        let child = Process()
        child.currentDirectoryURL = root
        child.executableURL = root.appendingPathComponent(".venv/bin/python")
        child.arguments = ["-I", "-u", "-c", "from tg_scope.cli import main; main()",
                           "panel", "--web-login", "--menu-bar"]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        child.environment = env
        let pipe = Pipe()
        child.standardInput = pipe
        child.standardOutput = FileHandle.nullDevice
        child.standardError = FileHandle.nullDevice
        child.terminationHandler = { [weak self] finished in
            DispatchQueue.main.async { self?.didExit(finished) }
        }
        do {
            try child.run()
            process = child
            control = pipe.fileHandleForWriting
            lastOpen = Date()
        } catch {
            failed("Проверь доступ к папке проекта и наличие окружения .venv")
        }
    }

    private func failed(_ detail: String) {
        failure = "Ошибка запуска"
        let alert = NSAlert()
        alert.messageText = "Не удалось запустить TG Scope"
        alert.informativeText = detail
        alert.addButton(withTitle: "Повторить")
        alert.addButton(withTitle: "Закрыть")
        NSApp.activate(ignoringOtherApps: true)
        if alert.runModal() == .alertFirstButtonReturn {
            DispatchQueue.main.async { self.start() }
        } else {
            NSApp.terminate(nil)
        }
    }

    private func didExit(_ child: Process) {
        guard process === child else { return }
        process = nil
        control = nil
        if quitting {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else if restarting {
            restarting = false
            start()
        } else if child.terminationStatus == 0 {
            // An already running CLI instance opened the panel.
            NSApp.terminate(nil)
        } else {
            failed("Проверь браузер по умолчанию и доступ к папке проекта. Если служба уже запущена в Terminal, сначала останови её через Ctrl+C")
        }
    }

    @objc private func openPanel() {
        guard !quitting, !restarting else { return }
        guard let channel = control else { start(); return }
        guard Date().timeIntervalSince(lastOpen) > 1 else { return }
        lastOpen = Date()
        do {
            try channel.write(contentsOf: Data([0x4f]))
        } catch {
            restartService()
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openPanel()
        return false
    }

    private func stop() {
        try? control?.close()
        control = nil
        // During Telegram profile restoration the control pipe may not be watched yet.
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self, weak child = process] in
            if let child, self?.process === child, child.isRunning { child.interrupt() }
        }
    }

    @objc private func restartService() {
        guard !quitting, !restarting else { return }
        guard process != nil else { start(); return }
        restarting = true
        stop()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard process != nil else { return .terminateNow }
        quitting = true
        stop()
        return .terminateLater
    }
}

let app = NSApplication.shared
let launcher = Launcher()
app.setActivationPolicy(.accessory)
app.delegate = launcher
app.run()
