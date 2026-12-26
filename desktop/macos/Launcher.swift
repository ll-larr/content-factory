import AppKit
import Darwin
import Foundation

private let productName = "Content Factory"

private func panelProcess(bundle: URL, profile: URL, smoke: Bool = false) -> Process {
    let process = Process()
    process.executableURL = bundle.appendingPathComponent("runtime/python/bin/python3")
    process.currentDirectoryURL = bundle
    process.arguments = [
        "-I", "-B", "-X", "utf8", "-u", bundle.appendingPathComponent("scripts/macos_runtime.py").path,
        "--profile-dir", profile.path,
    ] + (smoke ? ["--smoke-test"] : [])
    if smoke {
        process.environment = ["HOME": profile.path, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"]
        process.standardInput = FileHandle.nullDevice
    }
    return process
}

private final class Launcher: NSObject, NSApplicationDelegate {
    private let profile: URL
    private let process: Process
    private let input = Pipe()
    private let output = Pipe()
    private var messages = Data()
    private var address: URL?
    private var launchError: String?
    private var outputClosed = false
    private var quitting = false
    private var ending = false

    init(bundle: URL, profile: URL) {
        self.profile = profile
        self.process = panelProcess(bundle: bundle, profile: profile)
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMenu()
        process.standardInput = input
        process.standardOutput = output
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
            }
            DispatchQueue.main.async { self?.receive(data) }
        }
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.processEnded() }
        }
        do {
            try process.run()
        } catch {
            output.fileHandleForReading.readabilityHandler = nil
            showNotice("Не удалось запустить приложение. Загрузите ZIP для вашего Mac и распакуйте его снова.")
            NSApp.terminate(nil)
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in
            guard let self, self.address == nil, self.process.isRunning, !self.quitting else { return }
            self.showNotice("Локальная панель не запустилась за 30 секунд.")
            NSApp.terminate(nil)
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openPanel()
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard process.isRunning else { return .terminateNow }
        guard !quitting else { return .terminateLater }
        quitting = true
        do {
            try input.fileHandleForWriting.write(contentsOf: Data("CF_STOP\n".utf8))
        } catch {
            try? input.fileHandleForWriting.close()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
            guard let self, self.quitting, self.process.isRunning else { return }
            self.process.terminate()
        }
        return .terminateLater
    }

    private func receive(_ data: Data) {
        if data.isEmpty {
            outputClosed = true
            processEnded()
            return
        }
        messages.append(data)
        while let end = messages.firstIndex(of: 10) {
            let line = String(decoding: messages[..<end], as: UTF8.self)
            messages.removeSubrange(messages.startIndex...end)
            if line.hasPrefix("CF_READY "), address == nil,
               let candidate = URL(string: String(line.dropFirst(9))),
               let port = candidate.port, (1024...65535).contains(port), port != 8765,
               candidate.absoluteString == "http://127.0.0.1:\(port)/" {
                address = candidate
                if !quitting { openPanel() }
            } else if line.hasPrefix("CF_ERROR ") {
                launchError = String(line.dropFirst(9).prefix(400))
            } else if line == "CF_BUSY", quitting {
                quitting = false
                NSApp.reply(toApplicationShouldTerminate: false)
                showNotice("Дождитесь завершения задачи в панели или остановите её перед выходом.")
            }
        }
    }

    private func processEnded() {
        guard !process.isRunning, outputClosed, !ending else { return }
        ending = true
        if quitting {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else {
            showNotice(launchError ?? "Локальная панель завершила работу. Запустите Content Factory снова.")
            NSApp.terminate(nil)
        }
    }

    private func setupMenu() {
        let main = NSMenu()
        let item = NSMenuItem()
        main.addItem(item)
        let menu = NSMenu(title: productName)
        item.submenu = menu
        menu.addItem(withTitle: "Открыть панель", action: #selector(openPanel), keyEquivalent: "o").target = self
        menu.addItem(withTitle: "Открыть папку данных", action: #selector(openProfile), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Релизы на GitHub", action: #selector(openReleases), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Завершить Content Factory", action: #selector(NSApplication.terminate(_:)),
                     keyEquivalent: "q").target = NSApp
        NSApp.mainMenu = main
    }

    @objc private func openPanel() {
        guard let address else {
            showNotice("Content Factory запускает локальную панель.")
            return
        }
        if !NSWorkspace.shared.open(address) {
            showNotice("Откройте в браузере \(address.absoluteString)")
        }
    }

    @objc private func openProfile() {
        if !NSWorkspace.shared.open(profile) {
            showNotice("Папка данных Content Factory находится по адресу \(profile.path)")
        }
    }

    @objc private func openReleases() {
        if let releases = URL(string: "https://github.com/ll-larr/content-factory/releases/latest") {
            NSWorkspace.shared.open(releases)
        }
    }

    private func showNotice(_ message: String) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = productName
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.runModal()
    }
}

guard let bundle = Bundle.main.resourceURL?.appendingPathComponent("app", isDirectory: true) else {
    exit(1)
}

let arguments = Array(CommandLine.arguments.dropFirst())
if arguments.first == "--smoke-test" {
    guard arguments.count == 3, arguments[1] == "--profile-dir", arguments[2].hasPrefix("/") else {
        fputs("Usage: Content Factory --smoke-test --profile-dir <absolute unused directory>\n", stderr)
        exit(2)
    }
    let process = panelProcess(bundle: bundle, profile: URL(fileURLWithPath: arguments[2]), smoke: true)
    do {
        try process.run()
        process.waitUntilExit()
        exit(process.terminationStatus)
    } catch {
        fputs("Unable to run the bundled Python interpreter. \(error)\n", stderr)
        exit(1)
    }
}

let application = NSApplication.shared
signal(SIGPIPE, SIG_IGN)
application.setActivationPolicy(.regular)
let profile = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/Content Factory", isDirectory: true)
private let launcher = Launcher(bundle: bundle, profile: profile)
application.delegate = launcher
application.run()
