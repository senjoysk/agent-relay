import AppKit
import Darwin
import Foundation
import UserNotifications

private let kNotifierVersion = "1.0.0"

private struct ArgError: Error {
    let message: String
}

private enum RunMode {
    case post(
        title: String,
        body: String,
        url: String?,
        fallbackUrl: String?,
        project: String?,
        threadId: String?,
        sound: Bool
    )
    case authorize
    case check
    case openUrl(url: String, fallbackUrl: String?, dryRun: Bool)
    case version
    case activate
}

private func parseArgs(_ rawArgs: [String]) -> Result<RunMode, ArgError> {
    var args = Array(rawArgs.dropFirst())
    // Ignore macOS LaunchServices arguments like -psn_0_... or -AppleLanguages
    var filtered: [String] = []
    var i = 0
    while i < args.count {
        let a = args[i]
        if a.hasPrefix("-psn_") {
            i += 1
            continue
        }
        if a == "-NSDocumentRevisionsDebugMode" || a == "-ApplePersistenceIgnoreState" {
            i += 2
            continue
        }
        filtered.append(a)
        i += 1
    }
    args = filtered

    if args.isEmpty {
        return .success(.activate)
    }

    var mode = ""
    var title = "agent-relay"
    var body = ""
    var url: String? = nil
    var fallbackUrl: String? = nil
    var project: String? = nil
    var threadId: String? = nil
    var sound = false
    var dryRun = false

    func nextValue(_ idx: inout Int, _ flag: String) -> String? {
        guard idx + 1 < args.count else { return nil }
        idx += 1
        return args[idx]
    }

    var idx = 0
    while idx < args.count {
        let a = args[idx]
        switch a {
        case "--post":
            mode = "post"
        case "--authorize":
            mode = "authorize"
        case "--check":
            mode = "check"
        case "--version":
            mode = "version"
        case "--open-url":
            mode = "open-url"
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            url = v
        case "--title":
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            title = v
        case "--body":
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            body = v
        case "--url":
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            url = v
        case "--fallback-url":
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            fallbackUrl = v
        case "--project":
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            project = v
        case "--thread-id":
            guard let v = nextValue(&idx, a) else { return .failure(ArgError(message: "missing value for \(a)")) }
            threadId = v
        case "--sound":
            sound = true
        case "--dry-run":
            dryRun = true
        default:
            return .failure(ArgError(message: "unknown argument: \(a)"))
        }
        idx += 1
    }

    switch mode {
    case "post":
        return .success(.post(
            title: title,
            body: body,
            url: url,
            fallbackUrl: fallbackUrl,
            project: project,
            threadId: threadId,
            sound: sound
        ))
    case "authorize":
        return .success(.authorize)
    case "check":
        return .success(.check)
    case "version":
        return .success(.version)
    case "open-url":
        guard let u = url, !u.isEmpty else { return .failure(ArgError(message: "--open-url requires a URL")) }
        return .success(.openUrl(url: u, fallbackUrl: fallbackUrl, dryRun: dryRun))
    default:
        return .success(.activate)
    }
}

private func sanitizeAllowedURL(_ raw: String?) -> URL? {
    guard let s = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty else {
        return nil
    }
    if s.contains("\n") || s.contains("\r") || s.contains("\0") {
        return nil
    }
    guard let url = URL(string: s), let scheme = url.scheme?.lowercased() else {
        return nil
    }
    if scheme == "http" || scheme == "https" {
        guard let host = url.host, !host.isEmpty else { return nil }
        return url
    }
    if scheme == "file" {
        guard url.pathExtension.lowercased() == "html" else { return nil }
        return url
    }
    return nil
}

private func isLoopbackHost(_ host: String) -> Bool {
    let h = host.lowercased()
    return h == "127.0.0.1" || h == "localhost" || h == "::1"
}

private func isLocalPortReachable(host: String, port: Int, timeoutMs: Int32 = 250) -> Bool {
    var hints = addrinfo()
    hints.ai_family = AF_UNSPEC
    hints.ai_socktype = SOCK_STREAM
    var res: UnsafeMutablePointer<addrinfo>? = nil
    let portStr = String(port)
    let rc = getaddrinfo(host, portStr, &hints, &res)
    guard rc == 0, let first = res else { return false }
    defer { freeaddrinfo(first) }

    var cur: UnsafeMutablePointer<addrinfo>? = first
    while let info = cur {
        let fd = socket(info.pointee.ai_family, info.pointee.ai_socktype, info.pointee.ai_protocol)
        if fd >= 0 {
            defer { close(fd) }
            let flags = fcntl(fd, F_GETFL, 0)
            _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK)
            let connRc = connect(fd, info.pointee.ai_addr, info.pointee.ai_addrlen)
            if connRc == 0 {
                return true
            }
            if errno == EINPROGRESS {
                var pfd = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
                let prc = poll(&pfd, 1, timeoutMs)
                if prc > 0 {
                    var soErr: Int32 = 0
                    var len = socklen_t(MemoryLayout<Int32>.size)
                    if getsockopt(fd, SOL_SOCKET, SO_ERROR, &soErr, &len) == 0 && soErr == 0 {
                        return true
                    }
                }
            }
        }
        cur = info.pointee.ai_next
    }
    return false
}

private func resolveEffectiveTargetURL(urlString: String?, fallbackUrlString: String?) -> URL? {
    let primary = sanitizeAllowedURL(urlString)
    let fallback = sanitizeAllowedURL(fallbackUrlString)

    if let p = primary {
        if p.scheme?.lowercased() == "http",
           let host = p.host,
           isLoopbackHost(host),
           let fb = fallback,
           fb.isFileURL,
           FileManager.default.fileExists(atPath: fb.path) {
            let port = p.port ?? 80
            if !isLocalPortReachable(host: host, port: port) {
                return fb
            }
        }
        return p
    }
    if let fb = fallback {
        if !fb.isFileURL || FileManager.default.fileExists(atPath: fb.path) {
            return fb
        }
    }
    return nil
}

private func baseURLWithoutQueryOrFragment(_ url: URL) -> String {
    guard var comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
        return url.absoluteString
    }
    comps.query = nil
    comps.fragment = nil
    return comps.string ?? url.absoluteString
}

private func alternateLoopbackURL(_ urlString: String) -> String {
    guard var comps = URLComponents(string: urlString), let host = comps.host?.lowercased() else {
        return ""
    }
    if host == "127.0.0.1" {
        comps.host = "localhost"
        return comps.string ?? ""
    }
    if host == "localhost" {
        comps.host = "127.0.0.1"
        return comps.string ?? ""
    }
    return ""
}

private func runAppleScriptWithTimeout(script: String, argv: [String], timeoutSec: TimeInterval = 2.5) -> String? {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    proc.arguments = ["-e", script, "--"] + argv
    let outPipe = Pipe()
    proc.standardOutput = outPipe
    proc.standardError = FileHandle.nullDevice

    let done = DispatchSemaphore(value: 0)
    proc.terminationHandler = { _ in done.signal() }

    do {
        try proc.run()
    } catch {
        return nil
    }

    if done.wait(timeout: .now() + timeoutSec) == .timedOut {
        proc.terminate()
        return nil
    }
    guard proc.terminationStatus == 0 else { return nil }
    let data = outPipe.fileHandleForReading.readDataToEndOfFile()
    return String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
}

private func focusExistingBrowserTab(for url: URL) -> Bool {
    guard let appURL = NSWorkspace.shared.urlForApplication(toOpen: url),
          let bundle = Bundle(url: appURL),
          let bundleId = bundle.bundleIdentifier else {
        return false
    }

    // Only query the default browser if it is already running (avoid launching or prompting other apps).
    let isRunning = NSWorkspace.shared.runningApplications.contains {
        $0.bundleIdentifier == bundleId && !$0.isTerminated
    }
    guard isRunning else { return false }

    let targetBase = baseURLWithoutQueryOrFragment(url)
    let altBase = alternateLoopbackURL(targetBase)

    let chromiumBundles: Set<String> = [
        "com.google.Chrome",
        "com.google.Chrome.canary",
        "com.brave.Browser",
        "com.microsoft.edgemac",
        "com.vivaldi.Vivaldi",
        "org.chromium.Chromium",
    ]
    let safariBundles: Set<String> = [
        "com.apple.Safari",
        "com.apple.SafariTechnologyPreview",
    ]
    let arcBundles: Set<String> = [
        "company.thebrowser.Browser",
    ]

    let matchExpr = """
    on urlMatches(u, targetBase, altBase)
      if u is targetBase or u starts with (targetBase & "?") or u starts with (targetBase & "#") then return true
      if altBase is not "" then
        if u is altBase or u starts with (altBase & "?") or u starts with (altBase & "#") then return true
      end if
      return false
    end urlMatches
    """

    let script: String
    if chromiumBundles.contains(bundleId) {
        script = """
        \(matchExpr)
        on run argv
          set targetBase to item 1 of argv
          set altBase to item 2 of argv
          set bid to item 3 of argv
          tell application id bid
            repeat with w in windows
              set tabIdx to 0
              repeat with t in tabs of w
                set tabIdx to tabIdx + 1
                set u to URL of t
                if my urlMatches(u, targetBase, altBase) then
                  set active tab index of w to tabIdx
                  set index of w to 1
                  activate
                  return "FOUND"
                end if
              end repeat
            end repeat
          end tell
          return "NOT_FOUND"
        end run
        """
    } else if safariBundles.contains(bundleId) {
        script = """
        \(matchExpr)
        on run argv
          set targetBase to item 1 of argv
          set altBase to item 2 of argv
          set bid to item 3 of argv
          tell application id bid
            repeat with w in windows
              repeat with t in tabs of w
                set u to URL of t
                if my urlMatches(u, targetBase, altBase) then
                  set current tab of w to t
                  set index of w to 1
                  activate
                  return "FOUND"
                end if
              end repeat
            end repeat
          end tell
          return "NOT_FOUND"
        end run
        """
    } else if arcBundles.contains(bundleId) {
        script = """
        \(matchExpr)
        on run argv
          set targetBase to item 1 of argv
          set altBase to item 2 of argv
          set bid to item 3 of argv
          tell application id bid
            repeat with w in windows
              repeat with t in tabs of w
                set u to URL of t
                if my urlMatches(u, targetBase, altBase) then
                  select t
                  set index of w to 1
                  activate
                  return "FOUND"
                end if
              end repeat
            end repeat
          end tell
          return "NOT_FOUND"
        end run
        """
    } else {
        return false
    }

    return runAppleScriptWithTimeout(script: script, argv: [targetBase, altBase, bundleId]) == "FOUND"
}

@discardableResult
private func openDashboard(urlString: String?, fallbackUrlString: String?, dryRun: Bool = false) -> Bool {
    guard let targetURL = resolveEffectiveTargetURL(urlString: urlString, fallbackUrlString: fallbackUrlString) else {
        return false
    }
    if dryRun {
        print(targetURL.absoluteString)
        return true
    }
    if focusExistingBrowserTab(for: targetURL) {
        return true
    }
    return NSWorkspace.shared.open(targetURL)
}

private final class NotifierDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    private let mode: RunMode
    private var exitCode: Int32 = 0
    private var handledNotificationClick = false
    private var idleTimer: Timer?

    init(mode: RunMode) {
        self.mode = mode
        super.init()
    }

    func applicationWillFinishLaunching(_ notification: Notification) {
        UNUserNotificationCenter.current().delegate = self
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        switch mode {
        case .version:
            print(kNotifierVersion)
            finish(0)

        case .openUrl(let url, let fallbackUrl, let dryRun):
            let ok = openDashboard(urlString: url, fallbackUrlString: fallbackUrl, dryRun: dryRun)
            finish(ok ? 0 : 1, delay: dryRun ? 0 : 0.15)

        case .check:
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                let label: String
                switch settings.authorizationStatus {
                case .authorized: label = "authorized"
                case .denied: label = "denied"
                case .notDetermined: label = "notDetermined"
                case .provisional: label = "provisional"
                @unknown default: label = "unknown"
                }
                print(label)
                self.finish(0)
            }

        case .authorize:
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { granted, error in
                if let err = error {
                    fputs("error: \(err.localizedDescription)\n", stderr)
                    self.finish(1)
                    return
                }
                print(granted ? "authorized" : "denied")
                self.finish(granted ? 0 : 3)
            }

        case .post(let title, let body, let url, let fallbackUrl, let project, let threadId, let sound):
            let center = UNUserNotificationCenter.current()
            center.requestAuthorization(options: [.alert, .sound]) { granted, error in
                if let err = error {
                    fputs("error: \(err.localizedDescription)\n", stderr)
                    self.finish(1)
                    return
                }
                guard granted else {
                    fputs("authorization denied\n", stderr)
                    self.finish(3)
                    return
                }
                let content = UNMutableNotificationContent()
                content.title = title
                content.body = body
                if let tid = threadId, !tid.isEmpty {
                    content.threadIdentifier = tid
                } else if let proj = project, !proj.isEmpty {
                    content.threadIdentifier = "agent-relay:\(proj)"
                } else {
                    content.threadIdentifier = "agent-relay"
                }
                if sound {
                    content.sound = .default
                }
                var info: [AnyHashable: Any] = [:]
                if let validUrl = sanitizeAllowedURL(url) {
                    info["url"] = validUrl.absoluteString
                }
                if let validFb = sanitizeAllowedURL(fallbackUrl) {
                    info["fallbackUrl"] = validFb.absoluteString
                }
                if let proj = project, !proj.isEmpty {
                    info["project"] = proj
                }
                content.userInfo = info

                let req = UNNotificationRequest(
                    identifier: UUID().uuidString,
                    content: content,
                    trigger: nil
                )
                center.add(req) { addError in
                    if let err = addError {
                        fputs("error: \(err.localizedDescription)\n", stderr)
                        self.finish(1)
                        return
                    }
                    self.finish(0, delay: 0.1)
                }
            }

        case .activate:
            // Launched by Notification Center when user clicks a notification.
            // Wait briefly for didReceive(_:withCompletionHandler:), then exit cleanly.
            scheduleIdleExit(seconds: 3.0)
        }
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .list])
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        handledNotificationClick = true
        idleTimer?.invalidate()

        if response.actionIdentifier != UNNotificationDismissActionIdentifier {
            let info = response.notification.request.content.userInfo
            let url = info["url"] as? String
            let fallbackUrl = info["fallbackUrl"] as? String
            _ = openDashboard(urlString: url, fallbackUrlString: fallbackUrl)
        }

        completionHandler()
        finish(0, delay: 0.3)
    }

    private func scheduleIdleExit(seconds: TimeInterval) {
        DispatchQueue.main.async {
            self.idleTimer?.invalidate()
            self.idleTimer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { _ in
                if !self.handledNotificationClick {
                    self.finish(0)
                }
            }
        }
    }

    private func finish(_ code: Int32, delay: TimeInterval = 0) {
        exitCode = code
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
            if case .post = self.mode, self.handledNotificationClick {
                // If a click arrived during post, give it a moment to finish.
                return
            }
            fflush(stdout)
            fflush(stderr)
            exit(self.exitCode)
        }
    }
}

private let parsed = parseArgs(CommandLine.arguments)
private let mode: RunMode
switch parsed {
case .success(let m):
    mode = m
case .failure(let err):
    fputs("AgentRelayNotifier: \(err.message)\n", stderr)
    exit(2)
}

// Fast paths that do not need UNUserNotificationCenter / AppKit run loop
switch mode {
case .version:
    print(kNotifierVersion)
    exit(0)
case .openUrl(let url, let fallbackUrl, let dryRun):
    let ok = openDashboard(urlString: url, fallbackUrlString: fallbackUrl, dryRun: dryRun)
    exit(ok ? 0 : 1)
default:
    break
}

private let app = NSApplication.shared
app.setActivationPolicy(.accessory)
private let delegate = NotifierDelegate(mode: mode)
app.delegate = delegate
app.run()
