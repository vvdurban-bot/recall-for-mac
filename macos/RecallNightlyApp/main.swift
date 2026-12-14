// Recall Nightly — a tiny background app that runs macos/nightly.sh (new documents + backup).
//
// Why an app: macOS (TCC) refuses a plain launchd script access to the Google Drive for Mac
// folder (~/Library/CloudStorage/GoogleDrive-*). A real app bundle can be granted that access
// once (Desktop folder, files managed by Google Drive → Allow), and the bash script it starts
// inherits the permission. launchd (com.recall.backup) opens this app.
import Foundation

let projectDir = Bundle.main.object(forInfoDictionaryKey: "RecallProjectDir") as? String
    ?? NSString(string: "~/Recall").expandingTildeInPath

// Touch the Desktop and Drive folders first so the permission prompts are attributed to this app.
_ = try? FileManager.default.contentsOfDirectory(atPath: NSString(string: "~/Desktop").expandingTildeInPath)
let cloud = URL(fileURLWithPath: NSString(string: "~/Library/CloudStorage").expandingTildeInPath)
if let items = try? FileManager.default.contentsOfDirectory(atPath: cloud.path) {
    for name in items where name.hasPrefix("GoogleDrive-") {
        _ = try? FileManager.default.contentsOfDirectory(atPath: cloud.appendingPathComponent(name).path)
    }
}

let p = Process()
p.executableURL = URL(fileURLWithPath: "/bin/bash")
p.arguments = [projectDir + "/macos/nightly.sh"] + CommandLine.arguments.dropFirst()
p.currentDirectoryURL = URL(fileURLWithPath: projectDir)
do {
    try p.run()
    p.waitUntilExit()
    exit(p.terminationStatus)
} catch {
    FileHandle.standardError.write("Recall Nightly: cannot start nightly.sh: \(error)\n".data(using: .utf8)!)
    exit(1)
}
