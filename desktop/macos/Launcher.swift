import AppKit
import Darwin
import Foundation

private let productName = "Content Factory"
private let bundleIdentifier = "com.contentfactory.desktop"
private let updateArgument = "--update-handoff"
private let updateSmokeArgument = "--update-smoke-test"
private let fallbackNotice = "Не удалось применить обновление. Запущена предыдущая версия Content Factory."
private let startupNotice = "Не удалось запустить приложение. Загрузите ZIP для вашего Mac и распакуйте его снова."

private struct LaunchFailure: Error {
    let message: String
    init(_ message: String = startupNotice) { self.message = message }
}

private func isHash(_ value: String) -> Bool {
    let bytes = value.utf8
    return bytes.count == 40 && bytes.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
}

private func panelAddress(_ value: String) -> URL? {
    guard let url = URL(string: value), let port = url.port, (1024...65535).contains(port),
          port != 8765, value == "http://127.0.0.1:\(port)/" else { return nil }
    return url
}

private struct UpdateVersion: Codable, Equatable {
    let version: String
    let cdhash: String

    var isValid: Bool { isHash(version) && isHash(cdhash) }

    static func parse(_ line: String) -> Self? {
        let fields = line.split(separator: " ", omittingEmptySubsequences: false)
        guard fields.count == 3, fields[0] == "CF_UPDATE" else { return nil }
        let update = Self(version: String(fields[1]), cdhash: String(fields[2]))
        return update.isValid ? update : nil
    }
}

private struct ActiveUpdate: Codable {
    // Anchor the selection to the original ZIP so a manual replacement can recover the app.
    let anchor: String
    let active: UpdateVersion
    let previous: UpdateVersion?
}

private struct Handoff: Codable {
    let selection: ActiveUpdate
    let publish: Bool
    let previousAddress: String?
    let recovered: Bool
}

private func infoAt(_ path: URL) throws -> stat? {
    var info = stat()
    if lstat(path.path, &info) == 0 { return info }
    if errno == ENOENT { return nil }
    throw LaunchFailure()
}

private func isPrivate(_ info: stat) -> Bool {
    info.st_uid == geteuid() && (info.st_mode & 0o077) == 0
}

private func regularFile(_ info: stat) -> Bool {
    (info.st_mode & mode_t(S_IFMT)) == mode_t(S_IFREG) && info.st_nlink == 1
}

private func realDirectory(_ url: URL, privateOnly: Bool = false) throws {
    guard let info = try infoAt(url), (info.st_mode & mode_t(S_IFMT)) == mode_t(S_IFDIR),
          !privateOnly || isPrivate(info) else { throw LaunchFailure() }
}

private func canonicalProfile(_ requested: URL) -> URL {
    requested.deletingLastPathComponent().resolvingSymlinksInPath()
        .appendingPathComponent(requested.lastPathComponent, isDirectory: true)
}

private func readFile(_ path: URL, limit: Int, privateOnly: Bool = false) throws -> Data {
    let descriptor = open(path.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
    guard descriptor >= 0 else { throw LaunchFailure() }
    let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
    var info = stat()
    guard fstat(descriptor, &info) == 0, regularFile(info), info.st_size <= limit,
          !privateOnly || isPrivate(info) else { throw LaunchFailure() }
    let data = try handle.read(upToCount: limit + 1) ?? Data()
    guard data.count <= limit else { throw LaunchFailure() }
    return data
}

private final class Profile {
    let directory: URL
    let lock: Int32
    private var updates: URL { directory.appendingPathComponent("updates", isDirectory: true) }
    private var activeFile: URL { updates.appendingPathComponent("active.json") }

    init(_ requested: URL, bundle: URL, inheritedLock: Int32?) throws {
        let profile = canonicalProfile(requested)
        let app = bundle.resolvingSymlinksInPath().path
        guard profile.path != app, !profile.path.hasPrefix(app + "/") else { throw LaunchFailure() }
        try FileManager.default.createDirectory(
            at: profile, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700]
        )
        try realDirectory(profile, privateOnly: true)

        let path = profile.appendingPathComponent("launcher.lock")
        let descriptor = inheritedLock ?? open(path.path, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, mode_t(0o600))
        guard descriptor >= 0 else { throw LaunchFailure() }
        var retained = false
        defer { if !retained { close(descriptor) } }
        var info = stat()
        guard fstat(descriptor, &info) == 0, regularFile(info), isPrivate(info),
              let named = try infoAt(path), named.st_dev == info.st_dev, named.st_ino == info.st_ino,
              fcntl(descriptor, F_SETFD, FD_CLOEXEC) == 0 else { throw LaunchFailure() }
        guard flock(descriptor, LOCK_EX | LOCK_NB) == 0 else {
            throw LaunchFailure("Content Factory уже запущен. Откройте панель через значок приложения в Dock.")
        }
        retained = true
        directory = profile
        lock = descriptor
    }

    deinit { close(lock) }

    func active() throws -> ActiveUpdate? {
        guard try infoAt(updates) != nil else { return nil }
        try realDirectory(updates, privateOnly: true)
        guard try infoAt(activeFile) != nil else { return nil }
        let record = try JSONDecoder().decode(ActiveUpdate.self, from: readFile(activeFile, limit: 4096, privateOnly: true))
        guard isHash(record.anchor) else { throw LaunchFailure() }
        return record
    }

    func activate(_ record: ActiveUpdate) throws {
        try realDirectory(updates, privateOnly: true)
        if let info = try infoAt(activeFile), !regularFile(info) || !isPrivate(info) {
            throw LaunchFailure()
        }
        var template = updates.appendingPathComponent(".active-XXXXXX").path.utf8CString
        let descriptor = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard descriptor >= 0 else { throw LaunchFailure() }
        let temporary = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        defer { unlink(temporary) }
        let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        try handle.write(contentsOf: JSONEncoder().encode(record))
        try handle.synchronize()
        try handle.close()
        guard rename(temporary, activeFile.path) == 0 else { throw LaunchFailure() }
    }

    func clearActive() {
        guard (try? realDirectory(updates, privateOnly: true)) != nil,
              let info = try? infoAt(activeFile), regularFile(info), isPrivate(info) else { return }
        try? FileManager.default.removeItem(at: activeFile)
    }

    func managedBundle(_ update: UpdateVersion) -> URL {
        updates.appendingPathComponent(update.version, isDirectory: true)
            .appendingPathComponent(productName + ".app", isDirectory: true)
    }

    func candidate(_ update: UpdateVersion) throws -> URL {
        guard update.isValid else { throw LaunchFailure() }
        let bundle = managedBundle(update)
        let contents = bundle.appendingPathComponent("Contents", isDirectory: true)
        let macOS = contents.appendingPathComponent("MacOS", isDirectory: true)
        let resources = contents.appendingPathComponent("Resources", isDirectory: true)
        let payload = resources.appendingPathComponent("app", isDirectory: true)
        try realDirectory(updates, privateOnly: true)
        try realDirectory(bundle.deletingLastPathComponent(), privateOnly: true)
        for path in [bundle, contents, macOS, resources, payload] {
            try realDirectory(path)
        }

        let executable = macOS.appendingPathComponent(productName)
        guard let executableInfo = try infoAt(executable), regularFile(executableInfo),
              FileManager.default.isExecutableFile(atPath: executable.path) else { throw LaunchFailure() }
        let marker = try readFile(payload.appendingPathComponent("desktop-build-sha.txt"), limit: 41)
        let metadata = try readFile(contents.appendingPathComponent("Info.plist"), limit: 65536)
        let info = try PropertyListSerialization.propertyList(from: metadata, options: [], format: nil) as? [String: Any]
        guard marker == Data("\(update.version)\n".utf8),
              info?["CFBundleIdentifier"] as? String == bundleIdentifier,
              info?["CFBundleExecutable"] as? String == productName,
              info?["CFBundlePackageType"] as? String == "APPL",
              info?["ContentFactoryBuildRevision"] as? String == update.version else { throw LaunchFailure() }
        return bundle
    }

    func verifiedExecutable(_ update: UpdateVersion) throws -> URL {
        let bundle = try candidate(update)
        _ = try codeSign(["--verify", "--deep", "--strict", bundle.path])
        let signature = try codeSign(["--display", "--verbose=4", bundle.path])
        let hashes = signature.split(separator: "\n").filter { $0.hasPrefix("CDHash=") }
        guard hashes == [Substring("CDHash=\(update.cdhash)")] else { throw LaunchFailure() }
        return bundle.appendingPathComponent("Contents/MacOS").appendingPathComponent(productName)
    }

    func awaitPanelUnlock() {
        let path = directory.appendingPathComponent("panel.lock")
        let descriptor = open(path.path, O_RDWR | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
        guard descriptor >= 0 else { return }
        defer { close(descriptor) }
        var info = stat()
        guard fstat(descriptor, &info) == 0, regularFile(info), isPrivate(info) else { return }
        let deadline = DispatchTime.now() + 8
        while flock(descriptor, LOCK_EX | LOCK_NB) != 0, errno == EWOULDBLOCK, DispatchTime.now() < deadline {
            usleep(50_000)
        }
    }
}

private func codeSign(_ arguments: [String]) throws -> String {
    let process = Process()
    let output = Pipe()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
    process.arguments = arguments
    process.environment = ["LC_ALL": "C"]
    process.standardInput = FileHandle.nullDevice
    process.standardOutput = output
    process.standardError = output
    try process.run()
    DispatchQueue.global().asyncAfter(deadline: .now() + 180) {
        if process.isRunning { kill(process.processIdentifier, SIGKILL) }
    }
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { throw LaunchFailure() }
    return String(decoding: data, as: UTF8.self)
}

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

private func checkSpawn(_ result: Int32) throws {
    if result != 0 { throw LaunchFailure() }
}

private func spawnCandidate(executable: URL, profile: Profile, handoff: Handoff, smoke: Bool) throws -> (pid_t, Pipe) {
    let ready = Pipe()
    let writer = ready.fileHandleForWriting
    let message = try JSONEncoder().encode(handoff).base64EncodedString()
    let command = [executable.path, updateArgument, profile.directory.path, String(profile.lock),
                   String(writer.fileDescriptor), message, smoke ? "smoke" : "app"]
    let argv = command.map { strdup($0) }
    let environment = ProcessInfo.processInfo.environment.map { strdup("\($0.key)=\($0.value)") }
    defer {
        argv.forEach { free($0) }
        environment.forEach { free($0) }
    }
    guard !argv.contains(where: { $0 == nil }), !environment.contains(where: { $0 == nil }) else {
        throw LaunchFailure()
    }

    var actions: posix_spawn_file_actions_t?
    try checkSpawn(posix_spawn_file_actions_init(&actions))
    defer { posix_spawn_file_actions_destroy(&actions) }
    var attributes: posix_spawnattr_t?
    try checkSpawn(posix_spawnattr_init(&attributes))
    defer { posix_spawnattr_destroy(&attributes) }
    try checkSpawn(posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_CLOEXEC_DEFAULT)))
    // Both launchers share the same flock until the candidate confirms readiness.
    let standardStreams = [STDIN_FILENO, STDOUT_FILENO, STDERR_FILENO].filter { fcntl($0, F_GETFD) >= 0 }
    for descriptor in standardStreams + [profile.lock, writer.fileDescriptor] {
        try checkSpawn(posix_spawn_file_actions_addinherit_np(&actions, descriptor))
    }

    var pid: pid_t = 0
    try checkSpawn(posix_spawn(&pid, executable.path, &actions, &attributes, argv + [nil], environment + [nil]))
    try? writer.close()
    return (pid, ready)
}

private func awaitCandidate(_ pid: pid_t, pipe: Pipe, profile: Profile, completion: @escaping (Bool) -> Void) {
    DispatchQueue.global(qos: .utility).async {
        let handle = pipe.fileHandleForReading
        var descriptor = pollfd(fd: handle.fileDescriptor, events: Int16(POLLIN), revents: 0)
        let response = poll(&descriptor, 1, 45_000) > 0 && descriptor.revents & Int16(POLLIN) != 0
        let ready = response && (try? handle.read(upToCount: 1)) == Data([1])
        if ready {
            DispatchQueue.main.async { completion(true) }
        } else {
            kill(pid, SIGKILL)
        }
        try? handle.close()
        var status: Int32 = 0
        while waitpid(pid, &status, 0) < 0 && errno == EINTR {}
        if !ready {
            // The failed launcher's stdin closure shuts its panel down before fallback.
            profile.awaitPanelUnlock()
            DispatchQueue.main.async { completion(false) }
        }
    }
}

private final class Panel {
    let process: Process
    let input = Pipe()
    private let output = Pipe()
    private var messages = Data()
    private var discardLine = false
    private var outputClosed = false
    private var finished = false

    var onLine: ((String) -> Void)?
    var onExit: ((Int32) -> Void)?

    init(bundle: URL, profile: URL) {
        process = panelProcess(bundle: bundle, profile: profile)
    }

    func start() throws {
        process.standardInput = input
        process.standardOutput = output
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil }
            DispatchQueue.main.async { self?.receive(data) }
        }
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.processEnded() }
        }
        do {
            try process.run()
        } catch {
            output.fileHandleForReading.readabilityHandler = nil
            throw error
        }
    }

    func stop() {
        do {
            try input.fileHandleForWriting.write(contentsOf: Data("CF_STOP\n".utf8))
        } catch {
            try? input.fileHandleForWriting.close()
        }
    }

    func forceStop() {
        guard process.isRunning else { return }
        process.terminate()
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
            guard let self, self.process.isRunning else { return }
            kill(self.process.processIdentifier, SIGKILL)
        }
    }

    private func receive(_ data: Data) {
        if data.isEmpty {
            outputClosed = true
            processEnded()
            return
        }
        messages.append(data)
        while let end = messages.firstIndex(of: 10) {
            if !discardLine && end - messages.startIndex <= 8192 {
                onLine?(String(decoding: messages[..<end], as: UTF8.self))
            }
            discardLine = false
            messages.removeSubrange(messages.startIndex...end)
        }
        if messages.count > 8192 {
            discardLine = true
            messages.removeAll(keepingCapacity: true)
        }
    }

    private func processEnded() {
        guard !process.isRunning, outputClosed, !finished else { return }
        finished = true
        onExit?(process.terminationStatus)
    }
}

private final class Launcher: NSObject, NSApplicationDelegate {
    private let bundle: URL
    private let profile: Profile
    private let revision: String
    private let smoke: Bool
    private let handoff: Handoff?
    private var anchor: String
    private var runningVersion: UpdateVersion?
    private var recoverySelection: ActiveUpdate?
    private var readiness: FileHandle?
    private var panel: Panel?
    private var address: URL?
    private var previousAddress: URL?
    private var update: UpdateVersion?
    private var sawUpdate = false
    private var launchError: String?
    private var recovered = false
    private var clearActiveOnReady = false
    private var switching = false
    private var quitting = false
    private var ending = false

    init(bundle: URL, profile: Profile, revision: String, smoke: Bool, handoff: Handoff?, readiness: FileHandle?) {
        self.bundle = bundle
        self.profile = profile
        self.revision = revision
        self.smoke = smoke
        self.handoff = handoff
        self.anchor = handoff?.selection.anchor ?? revision
        self.runningVersion = handoff?.selection.active
        self.readiness = readiness
        self.previousAddress = handoff?.previousAddress.flatMap(panelAddress)
        self.recovered = handoff?.recovered ?? false
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMenu()
        start()
    }

    func start() {
        if handoff == nil {
            do {
                if let current = try profile.active() {
                    if current.anchor == revision {
                        tryActive(current)
                        return
                    }
                    if current.active.version == revision,
                       profile.managedBundle(current.active).path == Bundle.main.bundleURL.resolvingSymlinksInPath().path {
                        startManaged(current)
                        return
                    }
                }
            } catch {
                recovered = true
                clearActiveOnReady = true
            }
        }
        startPanel()
    }

    private func tryActive(_ current: ActiveUpdate) {
        startCandidate(Handoff(selection: current, publish: false, previousAddress: nil, recovered: false)) {
            self.tryPrevious(current, onFailure: self.startOriginal)
        }
    }

    private func tryPrevious(_ current: ActiveUpdate, onFailure: @escaping () -> Void) {
        guard let previous = current.previous, previous != current.active else { onFailure(); return }
        let fallback = ActiveUpdate(anchor: current.anchor, active: previous, previous: nil)
        startCandidate(Handoff(selection: fallback, publish: true, previousAddress: nil, recovered: true),
                       onFailure: onFailure)
    }

    private func startManaged(_ current: ActiveUpdate) {
        switching = true
        DispatchQueue.global(qos: .userInitiated).async {
            let verified = (try? self.profile.verifiedExecutable(current.active)) != nil
            DispatchQueue.main.async {
                self.switching = false
                if verified {
                    self.anchor = current.anchor
                    self.runningVersion = current.active
                    self.recoverySelection = current
                    self.startPanel()
                } else {
                    self.recoverManaged(current)
                }
            }
        }
    }

    private func recoverManaged(_ current: ActiveUpdate) {
        tryPrevious(current) { self.failedToStart(startupNotice) }
    }

    private func startOriginal() {
        clearActiveOnReady = true
        recovered = true
        startPanel()
    }

    private func startCandidate(_ plan: Handoff, onFailure: @escaping () -> Void) {
        switching = true
        DispatchQueue.global(qos: .userInitiated).async {
            let attempt = Result {
                let executable = try self.profile.verifiedExecutable(plan.selection.active)
                return try spawnCandidate(executable: executable, profile: self.profile, handoff: plan, smoke: self.smoke)
            }
            DispatchQueue.main.async {
                switch attempt {
                case let .success((pid, ready)):
                    awaitCandidate(pid, pipe: ready, profile: self.profile) { running in
                        if running {
                            self.finish()
                        } else {
                            self.switching = false
                            onFailure()
                        }
                    }
                case .failure:
                    self.switching = false
                    onFailure()
                }
            }
        }
    }

    private func startPanel() {
        address = nil
        update = nil
        sawUpdate = false
        launchError = nil
        let server = Panel(bundle: bundle, profile: profile.directory)
        panel = server
        server.onLine = { [weak self] line in self?.receive(line) }
        server.onExit = { [weak self] status in self?.panelEnded(status) }
        do {
            try server.start()
        } catch {
            panelEnded(1, defaultError: startupNotice)
            return
        }
        if smoke {
            FileHandle.standardInput.readabilityHandler = { [weak self, weak server] handle in
                let data = handle.availableData
                if data.isEmpty || data == Data("CF_STOP\n".utf8) {
                    handle.readabilityHandler = nil
                    DispatchQueue.main.async {
                        guard let self, let server, self.panel === server else { return }
                        self.requestStop(server)
                    }
                }
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self, weak server] in
            guard let self, let server, self.panel === server, self.address == nil, !self.quitting else { return }
            self.launchError = "Локальная панель не запустилась за 30 секунд."
            server.forceStop()
        }
    }

    private func receive(_ line: String) {
        if line.hasPrefix("CF_READY "), address == nil, let url = panelAddress(String(line.dropFirst(9))) {
            panelReady(url)
        } else if line.hasPrefix("CF_ERROR ") {
            launchError = String(line.dropFirst(9).prefix(400))
        } else if line == "CF_BUSY", quitting {
            cancelQuit()
            showNotice("Дождитесь завершения задачи в панели или остановите её перед выходом.")
        } else if line == "CF_UPDATE" || line.hasPrefix("CF_UPDATE ") {
            update = sawUpdate ? nil : UpdateVersion.parse(line)
            sawUpdate = true
        }
    }

    private func panelReady(_ url: URL) {
        guard !quitting else { return }
        if let readiness, let handoff {
            if handoff.publish {
                do {
                    try profile.activate(handoff.selection)
                } catch {
                    launchError = startupNotice
                    panel?.forceStop()
                    return
                }
            }
            try? readiness.write(contentsOf: Data([1]))
            try? readiness.close()
            self.readiness = nil
            if !smoke { NSApp.setActivationPolicy(.regular) }
        }
        if clearActiveOnReady {
            profile.clearActive()
            clearActiveOnReady = false
        }
        address = url
        recoverySelection = nil
        if recovered {
            recovered = false
            if smoke {
                showNotice(fallbackNotice)
            } else {
                DispatchQueue.main.async { self.showNotice(fallbackNotice) }
            }
        }
        if smoke {
            emit("CF_READY \(url.absoluteString)")
        } else if url != previousAddress {
            openPanel()
        }
        previousAddress = nil
    }

    private func panelEnded(_ status: Int32,
                            defaultError: String = "Локальная панель завершила работу. Запустите Content Factory снова.") {
        if smoke { FileHandle.standardInput.readabilityHandler = nil }
        panel = nil
        if let address, sawUpdate {
            if quitting { cancelQuit() }
            previousAddress = address
            if status == 0, let update, update.version != revision {
                let selection = ActiveUpdate(anchor: anchor, active: update, previous: runningVersion)
                startCandidate(Handoff(selection: selection, publish: true,
                                       previousAddress: address.absoluteString, recovered: false)) {
                    self.recovered = true
                    self.startPanel()
                }
            } else {
                recovered = true
                startPanel()
            }
        } else if quitting {
            if smoke { finish() } else { NSApp.reply(toApplicationShouldTerminate: true) }
        } else if let recoverySelection {
            self.recoverySelection = nil
            recoverManaged(recoverySelection)
        } else {
            failedToStart(launchError ?? defaultError)
        }
    }

    private func failedToStart(_ message: String) {
        if readiness == nil { showNotice(message) }
        finish(status: 1)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openPanel()
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if ending { return .terminateNow }
        if quitting { return .terminateLater }
        if switching || panel?.process.isRunning == false {
            DispatchQueue.main.async { self.showNotice("Дождитесь завершения обновления Content Factory.") }
            return .terminateCancel
        }
        guard let panel else { return .terminateNow }
        requestStop(panel)
        return .terminateLater
    }

    private func requestStop(_ panel: Panel) {
        guard !quitting else { return }
        quitting = true
        panel.stop()
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self, weak panel] in
            guard let self, let panel, self.panel === panel, self.quitting else { return }
            panel.forceStop()
        }
    }

    private func cancelQuit() {
        quitting = false
        if !smoke { NSApp.reply(toApplicationShouldTerminate: false) }
    }

    private func finish(status: Int32 = 0) {
        if smoke || readiness != nil { exit(status) }
        ending = true
        NSApp.terminate(nil)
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
        guard let address, !switching else {
            showNotice("Content Factory запускает локальную панель.")
            return
        }
        if !NSWorkspace.shared.open(address) {
            showNotice("Откройте в браузере \(address.absoluteString)")
        }
    }

    @objc private func openProfile() {
        if !NSWorkspace.shared.open(profile.directory) {
            showNotice("Папка данных Content Factory находится по адресу \(profile.directory.path)")
        }
    }

    @objc private func openReleases() {
        if let releases = URL(string: "https://github.com/ll-larr/content-factory/releases/latest") {
            NSWorkspace.shared.open(releases)
        }
    }

    private func showNotice(_ message: String) {
        if smoke { emit("CF_ERROR \(message)"); return }
        appNotice(message)
    }
}

private func appNotice(_ message: String) {
    NSApplication.shared.activate(ignoringOtherApps: true)
    let alert = NSAlert()
    alert.messageText = productName
    alert.informativeText = message
    alert.addButton(withTitle: "OK")
    alert.runModal()
}

private func emit(_ message: String) {
    print(message)
    fflush(stdout)
}

private func absoluteProfile(_ path: String) -> URL? {
    guard path.hasPrefix("/"), path != "/", !path.split(separator: "/").contains("..") else { return nil }
    return URL(fileURLWithPath: path, isDirectory: true)
}

guard let bundle = Bundle.main.resourceURL?.appendingPathComponent("app", isDirectory: true) else {
    exit(1)
}

let arguments = Array(CommandLine.arguments.dropFirst())
if arguments.first == "--smoke-test" {
    guard arguments.count == 3, arguments[1] == "--profile-dir", let profile = absoluteProfile(arguments[2]) else {
        fputs("Usage: Content Factory --smoke-test --profile-dir <absolute unused directory>\n", stderr)
        exit(2)
    }
    let process = panelProcess(bundle: bundle, profile: profile, smoke: true)
    do {
        try process.run()
        process.waitUntilExit()
        exit(process.terminationStatus)
    } catch {
        fputs("Unable to run the bundled Python interpreter. \(error)\n", stderr)
        exit(1)
    }
}

private func runLauncher() throws {
    let defaultProfile = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/Content Factory", isDirectory: true)
    let app = Bundle.main.bundleURL
    guard Bundle.main.bundleIdentifier == bundleIdentifier,
          let revision = Bundle.main.object(forInfoDictionaryKey: "ContentFactoryBuildRevision") as? String,
          isHash(revision) else { throw LaunchFailure() }
    let profile: Profile
    var handoff: Handoff?
    var readiness: FileHandle?
    var smoke = false
    switch arguments.first {
    case updateArgument:
        guard arguments.count == 6, let requested = absoluteProfile(arguments[1]),
              let lockFD = Int32(arguments[2]), lockFD > 2, let readyFD = Int32(arguments[3]), readyFD > 2,
              lockFD != readyFD, let message = Data(base64Encoded: arguments[4]),
              ["app", "smoke"].contains(arguments[5]) else { throw LaunchFailure() }
        let plan = try JSONDecoder().decode(Handoff.self, from: message)
        guard isHash(plan.selection.anchor), plan.selection.active.version == revision,
              fcntl(readyFD, F_SETFD, FD_CLOEXEC) == 0 else { throw LaunchFailure() }
        profile = try Profile(requested, bundle: app, inheritedLock: lockFD)
        let expected = try profile.candidate(plan.selection.active)
        guard expected.path == app.resolvingSymlinksInPath().path else { throw LaunchFailure() }
        handoff = plan
        readiness = FileHandle(fileDescriptor: readyFD, closeOnDealloc: true)
        smoke = arguments[5] == "smoke"
    case updateSmokeArgument:
        let temporary = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
        guard arguments.count == 3, arguments[1] == "--profile-dir", let requested = absoluteProfile(arguments[2]),
              canonicalProfile(requested).path.hasPrefix(temporary.path + "/"),
              canonicalProfile(requested).path != canonicalProfile(defaultProfile).path else {
            fputs("Usage: Content Factory --update-smoke-test --profile-dir <directory under the system temporary folder>\n", stderr)
            exit(2)
        }
        profile = try Profile(requested, bundle: app, inheritedLock: nil)
        smoke = true
    default:
        profile = try Profile(defaultProfile, bundle: app, inheritedLock: nil)
    }
    let launcher = Launcher(bundle: bundle, profile: profile, revision: revision,
                            smoke: smoke, handoff: handoff, readiness: readiness)
    withExtendedLifetime(launcher) {
        if smoke {
            launcher.start()
            dispatchMain()
        }
        let application = NSApplication.shared
        application.setActivationPolicy(handoff == nil ? .regular : .accessory)
        application.delegate = launcher
        application.run()
    }
}

umask(0o077)
signal(SIGPIPE, SIG_IGN)
do {
    try runLauncher()
} catch {
    let message = (error as? LaunchFailure)?.message ?? startupNotice
    if arguments.first == updateSmokeArgument {
        emit("CF_ERROR \(message)")
    } else if arguments.first != updateArgument {
        NSApplication.shared.setActivationPolicy(.regular)
        appNotice(message)
    }
    exit(1)
}
