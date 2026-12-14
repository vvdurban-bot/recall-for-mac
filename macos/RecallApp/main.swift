// Recall.app — the native macOS shell for Recall.
//
// - Starts the Recall server (`.venv/bin/python app.py` in the project folder) as a child process,
//   unless one is already answering on the port; stops it on quit (only if this app started it).
//   Because the server is OUR child, macOS privacy prompts (microphone, system audio) name «Recall».
// - Shows the UI in its own window (WKWebView), with file pickers, downloads, JS dialogs;
//   external links open in the default browser.
// - A menu-bar item keeps Recall reachable when the window is closed.
//
// The project folder is read from Info.plist key `RecallProjectDir` (set by macos/build_app.sh)
// or the RECALL_PROJECT_DIR environment variable.

import AppKit
import WebKit

let port: Int = {
    if let s = Bundle.main.object(forInfoDictionaryKey: "RecallPort") as? String, let p = Int(s) { return p }
    return 5050
}()
let baseURL = URL(string: "http://127.0.0.1:\(port)/")!

func projectDir() -> String {
    if let env = ProcessInfo.processInfo.environment["RECALL_PROJECT_DIR"], !env.isEmpty { return env }
    return (Bundle.main.object(forInfoDictionaryKey: "RecallProjectDir") as? String) ?? ""
}

final class ServerController {
    var process: Process?
    var startedByUs = false
    let logURL: URL = {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Recall")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("server.log")
    }()

    func isUp(timeout: TimeInterval = 1.5) -> Bool {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/health"))
        req.timeoutInterval = timeout
        let sem = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            ok = (resp as? HTTPURLResponse)?.statusCode == 200
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + timeout + 0.5)
        return ok
    }

    func start() throws {
        if isUp() { return }
        let dir = projectDir()
        let python = (dir as NSString).appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python) else {
            throw NSError(domain: "Recall", code: 1, userInfo: [NSLocalizedDescriptionKey:
                "Python environment not found:\n\(python)\n\nRun the installer in the Recall folder first."])
        }
        // Append (a restart after a crash must keep the crash in the log); start fresh past 50 MB.
        let attrs = try? FileManager.default.attributesOfItem(atPath: logURL.path)
        let size = (attrs?[.size] as? NSNumber)?.intValue ?? 0
        if !FileManager.default.fileExists(atPath: logURL.path) || size > 50_000_000 {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }
        let log = try FileHandle(forWritingTo: logURL)
        log.seekToEndOfFile()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["app.py"]
        p.currentDirectoryURL = URL(fileURLWithPath: dir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        env["RECALL_LAUNCHER"] = "Recall.app"
        p.environment = env
        p.standardOutput = log
        p.standardError = log
        try p.run()
        process = p
        startedByUs = true
        // Keep the Mac awake while the server runs (overnight imports, Telegram, indexing) —
        // `-s` only applies on AC power, so on battery the Mac still sleeps normally.
        let awake = Process()
        awake.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        awake.arguments = ["-s", "-w", String(p.processIdentifier)]
        try? awake.run()
    }

    var stopping = false
    var restarts: [Date] = []

    /// Called once the UI is up: if the server we started dies later (e.g. out of memory),
    /// start it again instead of leaving a dead window and a Telegram listener with nowhere
    /// to deliver. At most 5 restarts per 30 minutes, then give up and say so.
    func supervise(onRestart: @escaping () -> Void, onGiveUp: @escaping () -> Void) {
        guard startedByUs, let p = process else { return }
        p.terminationHandler = { [weak self] _ in
            guard let self = self, !self.stopping else { return }
            let now = Date()
            self.restarts = self.restarts.filter { now.timeIntervalSince($0) < 1800 } + [now]
            if self.restarts.count > 5 { DispatchQueue.main.async { onGiveUp() }; return }
            if let h = try? FileHandle(forWritingTo: self.logURL) {
                h.seekToEndOfFile()
                h.write("\n[Recall.app] server exited (status \(p.terminationStatus)) — restarting in 10 s\n".data(using: .utf8)!)
                try? h.close()
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + 10) {
                guard !self.stopping else { return }
                do {
                    try self.start()
                    self.supervise(onRestart: onRestart, onGiveUp: onGiveUp)
                    onRestart()
                } catch {
                    DispatchQueue.main.async { onGiveUp() }
                }
            }
        }
    }

    func stop() {
        stopping = true
        guard startedByUs, let p = process, p.isRunning else { return }
        p.terminate()  // SIGTERM → Flask/threads shut down
        let deadline = Date().addingTimeInterval(8)
        while p.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.1) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var statusItem: NSStatusItem?
    let server = ServerController()
    var loaded = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        buildStatusItem()
        showLoading("Starting Recall…")
        DispatchQueue.global().async {
            do {
                try self.server.start()
            } catch {
                DispatchQueue.main.async { self.fatal(error.localizedDescription) }
                return
            }
            let deadline = Date().addingTimeInterval(240)
            while Date() < deadline {
                if self.server.isUp() {
                    DispatchQueue.main.async { self.loadUI() }
                    self.server.supervise(onRestart: {
                        // wait for the new server, then reload the page (the delegate lives as long as the app)
                        let until = Date().addingTimeInterval(240)
                        while Date() < until && !self.server.isUp() { Thread.sleep(forTimeInterval: 2) }
                        DispatchQueue.main.async { self.web.reload() }
                    }, onGiveUp: {
                        self.fatal("The Recall server keeps stopping.\nLog: \(self.server.logURL.path)")
                    })
                    return
                }
                if let p = self.server.process, !p.isRunning {
                    DispatchQueue.main.async {
                        self.fatal("The Recall server stopped while starting.\nLog: \(self.server.logURL.path)")
                    }
                    return
                }
                Thread.sleep(forTimeInterval: 1)
            }
            DispatchQueue.main.async { self.fatal("Recall did not start in 4 minutes.\nLog: \(self.server.logURL.path)") }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationWillTerminate(_ notification: Notification) {
        server.stop()
    }

    // MARK: UI

    func buildWindow() {
        let cfg = WKWebViewConfiguration()
        cfg.preferences.javaScriptCanOpenWindowsAutomatically = true
        cfg.websiteDataStore = .default()
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true
        if #available(macOS 13.3, *) { web.isInspectable = true }

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1360, height: 880),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Recall"
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("RecallMain")
        window.isReleasedWhenClosed = false
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func showWindow() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func showLoading(_ text: String) {
        let html = """
        <html><body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
        background:#f6f1e7;color:#3b3226;font:16px -apple-system,system-ui">
        <div style="text-align:center"><div style="font:600 34px Georgia,serif;margin-bottom:12px">Recall</div>
        <div>\(text)</div><div style="opacity:.6;margin-top:8px;font-size:13px">First start can take a minute.</div></div>
        </body></html>
        """
        web.loadHTMLString(html, baseURL: nil)
    }

    func loadUI() {
        loaded = true
        web.load(URLRequest(url: baseURL))
    }

    func fatal(_ msg: String) {
        let a = NSAlert()
        a.messageText = "Recall could not start"
        a.informativeText = msg
        a.addButton(withTitle: "Open log")
        a.addButton(withTitle: "Quit")
        if a.runModal() == .alertFirstButtonReturn {
            NSWorkspace.shared.open(server.logURL)
        }
        NSApp.terminate(nil)
    }

    func buildMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Recall", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Recall", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Recall", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Find", action: #selector(NSTextView.performFindPanelAction(_:)), keyEquivalent: "f")
        editItem.submenu = edit

        let viewItem = NSMenuItem()
        main.addItem(viewItem)
        let view = NSMenu(title: "View")
        view.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r")
        view.addItem(withTitle: "Back", action: #selector(goBack), keyEquivalent: "[")
        view.addItem(withTitle: "Forward", action: #selector(goForward), keyEquivalent: "]")
        view.addItem(.separator())
        view.addItem(withTitle: "Zoom In", action: #selector(zoomIn), keyEquivalent: "+")
        view.addItem(withTitle: "Zoom Out", action: #selector(zoomOut), keyEquivalent: "-")
        view.addItem(withTitle: "Actual Size", action: #selector(zoomReset), keyEquivalent: "0")
        view.addItem(.separator())
        view.addItem(withTitle: "Open in Browser", action: #selector(openInBrowser), keyEquivalent: "B")
        view.addItem(withTitle: "Show Server Log", action: #selector(openLog), keyEquivalent: "")
        viewItem.submenu = view

        let winItem = NSMenuItem()
        main.addItem(winItem)
        let win = NSMenu(title: "Window")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        win.addItem(withTitle: "Recall", action: #selector(showWindowAction), keyEquivalent: "1")
        winItem.submenu = win
        NSApp.windowsMenu = win
        NSApp.mainMenu = main
    }

    func buildStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let b = item.button {
            b.image = NSImage(systemSymbolName: "waveform.circle", accessibilityDescription: "Recall")
        }
        let m = NSMenu()
        m.addItem(withTitle: "Open Recall", action: #selector(showWindowAction), keyEquivalent: "")
        m.addItem(withTitle: "Record…", action: #selector(openRecord), keyEquivalent: "")
        m.addItem(withTitle: "Ask the archive…", action: #selector(openAsk), keyEquivalent: "")
        m.addItem(.separator())
        m.addItem(withTitle: "Quit Recall", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
        item.menu = m
        statusItem = item
    }

    @objc func showWindowAction() { showWindow() }
    @objc func reload() { if loaded { web.reload() } }
    @objc func goBack() { web.goBack() }
    @objc func goForward() { web.goForward() }
    @objc func zoomIn() { web.pageZoom = min(web.pageZoom + 0.1, 3) }
    @objc func zoomOut() { web.pageZoom = max(web.pageZoom - 0.1, 0.5) }
    @objc func zoomReset() { web.pageZoom = 1 }
    @objc func openInBrowser() { NSWorkspace.shared.open(web.url ?? baseURL) }
    @objc func openLog() { NSWorkspace.shared.open(server.logURL) }
    @objc func openRecord() { showWindow(); if loaded { web.load(URLRequest(url: baseURL.appendingPathComponent("record"))) } }
    @objc func openAsk() { showWindow(); if loaded { web.load(URLRequest(url: baseURL.appendingPathComponent("ask"))) } }

    // MARK: navigation — keep Recall inside, everything else to the browser

    func isLocal(_ url: URL?) -> Bool {
        guard let u = url else { return false }
        if u.scheme == "about" || u.scheme == "blob" || u.scheme == "data" { return true }
        return (u.host == "127.0.0.1" || u.host == "localhost") && (u.port ?? 80) == port
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload { decisionHandler(.download); return }
        if let url = action.request.url, !isLocal(url), action.navigationType == .linkActivated || action.targetFrame == nil {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if let http = response.response as? HTTPURLResponse,
           let disp = http.value(forHTTPHeaderField: "Content-Disposition"), disp.lowercased().contains("attachment") {
            decisionHandler(.download); return
        }
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.beginSheetModal(for: window) { r in completionHandler(r == .OK ? panel.url : nil) }
    }

    // target=_blank / window.open
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if isLocal(url) { webView.load(URLRequest(url: url)) } else { NSWorkspace.shared.open(url) }
        }
        return nil
    }

    // MARK: JS dialogs + file picker

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = "Recall"; a.informativeText = message
        a.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = "Recall"; a.informativeText = message
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert(); a.messageText = "Recall"; a.informativeText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 24))
        field.stringValue = defaultText ?? ""
        a.accessoryView = field
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.beginSheetModal(for: window) { r in completionHandler(r == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        retryIfServerGone()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        retryIfServerGone()
    }

    func retryIfServerGone() {
        guard loaded else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.web.reload() }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
