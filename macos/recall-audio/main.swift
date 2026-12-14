// recall-audio — the macOS native audio helper for Recall.
//
// Subcommands (all output goes to stdout; diagnostics to stderr):
//
//   recall-audio processes
//       JSON array of every Core Audio client process:
//       [{"pid", "responsible_pid", "bundle_id", "running_input", "running_output"}]
//       (the macOS equivalent of the WASAPI session enumeration in app_audio.py).
//
//   recall-audio tap --mode all|include|exclude [--pid N] [--rate 48000] [--channels 2]
//       Captures system audio through a Core Audio process tap (macOS 14.4+) and writes
//       raw s16le interleaved PCM at the requested rate/channels to stdout until stdin closes
//       or SIGTERM/SIGINT arrives.
//         all      — every process except this helper's parent (Recall itself);
//         include  — only the app whose process tree is rooted at --pid
//                    (helpers/XPC services are matched by their responsible pid);
//         exclude  — everything except that app.
//       The process list is re-resolved every 2 s, so an app that starts playing later
//       (a call that connects after the recording started) is picked up.
//
//   recall-audio screens
//       JSON array of displays: [{"id", "name", "x", "y", "width", "height", "scale", "primary"}].
//
// Build: macos/build.sh (swiftc -O, no Xcode project).

import AppKit
import AudioToolbox
import AVFoundation
import CoreAudio
import EventKit
import Foundation

// MARK: - helpers

func eprint(_ s: String) {
    FileHandle.standardError.write((s + "\n").data(using: .utf8)!)
}

func fail(_ s: String, code: Int32 = 1) -> Never {
    eprint("recall-audio: " + s)
    exit(code)
}

func addr(_ sel: AudioObjectPropertySelector,
          _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func getScalar<T>(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector, _ zero: T) -> T? {
    var a = addr(sel)
    var size = UInt32(MemoryLayout<T>.size)
    var value = zero
    let st = AudioObjectGetPropertyData(obj, &a, 0, nil, &size, &value)
    return st == noErr ? value : nil
}

func getString(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector) -> String? {
    var a = addr(sel)
    var size = UInt32(MemoryLayout<CFString?>.size)
    var value: Unmanaged<CFString>?
    let st = AudioObjectGetPropertyData(obj, &a, 0, nil, &size, &value)
    guard st == noErr, let v = value else { return nil }
    return v.takeRetainedValue() as String
}

func getObjectList(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector) -> [AudioObjectID] {
    var a = addr(sel)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(obj, &a, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(obj, &a, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

// responsibility_get_pid_responsible_for_pid — private but stable libSystem symbol; maps a
// helper / XPC service (Chrome Helper, WebKit GPU process) to the app that owns it.
typealias RespFn = @convention(c) (pid_t) -> pid_t
let respFn: RespFn? = {
    guard let h = dlopen(nil, RTLD_NOW), let sym = dlsym(h, "responsibility_get_pid_responsible_for_pid") else {
        return nil
    }
    return unsafeBitCast(sym, to: RespFn.self)
}()

func responsiblePid(_ pid: pid_t) -> pid_t {
    guard let f = respFn else { return pid }
    let r = f(pid)
    return r > 0 ? r : pid
}

struct AudioProc {
    let object: AudioObjectID
    let pid: pid_t
    let responsible: pid_t
    let bundleID: String
    let runningInput: Bool
    let runningOutput: Bool
}

func listProcesses() -> [AudioProc] {
    let sys = AudioObjectID(kAudioObjectSystemObject)
    return getObjectList(sys, kAudioHardwarePropertyProcessObjectList).compactMap { obj in
        guard let pid = getScalar(obj, kAudioProcessPropertyPID, pid_t(0)), pid > 0 else { return nil }
        return AudioProc(
            object: obj,
            pid: pid,
            responsible: responsiblePid(pid),
            bundleID: getString(obj, kAudioProcessPropertyBundleID) ?? "",
            runningInput: (getScalar(obj, kAudioProcessPropertyIsRunningInput, UInt32(0)) ?? 0) != 0,
            runningOutput: (getScalar(obj, kAudioProcessPropertyIsRunningOutput, UInt32(0)) ?? 0) != 0
        )
    }
}

func printJSON(_ value: Any) {
    let data = try! JSONSerialization.data(withJSONObject: value, options: [])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

// MARK: - processes

func cmdProcesses() {
    printJSON(listProcesses().map { p in
        [
            "pid": Int(p.pid),
            "responsible_pid": Int(p.responsible),
            "bundle_id": p.bundleID,
            "running_input": p.runningInput,
            "running_output": p.runningOutput,
        ] as [String: Any]
    })
}

// MARK: - screens

func cmdScreens() {
    let main = NSScreen.screens.first
    printJSON(NSScreen.screens.map { s -> [String: Any] in
        let id = (s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.intValue ?? 0
        return [
            "id": id,
            "name": s.localizedName,
            "x": Int(s.frame.origin.x),
            "y": Int(s.frame.origin.y),
            "width": Int(s.frame.size.width * s.backingScaleFactor),
            "height": Int(s.frame.size.height * s.backingScaleFactor),
            "scale": Double(s.backingScaleFactor),
            "primary": s == main,
        ]
    })
}

// MARK: - tap

final class Tapper {
    let mode: String
    let rootPid: pid_t
    let ownerPid: pid_t
    let outFormat: AVAudioFormat
    var tapID = AudioObjectID(kAudioObjectUnknown)
    var aggID = AudioObjectID(kAudioObjectUnknown)
    var procID: AudioDeviceIOProcID?
    var desc: CATapDescription!
    var currentObjects: [AudioObjectID] = []
    var converter: AVAudioConverter?
    var tapFormat: AVAudioFormat?
    let ioQueue = DispatchQueue(label: "recall.tap.io")
    let outQueue = DispatchQueue(label: "recall.tap.out")
    let out = FileHandle.standardOutput

    init(mode: String, rootPid: pid_t, ownerPid: pid_t, rate: Double, channels: AVAudioChannelCount) {
        self.mode = mode
        self.rootPid = rootPid
        self.ownerPid = ownerPid
        guard let f = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: rate,
                                    channels: channels, interleaved: true) else {
            fail("bad output format")
        }
        outFormat = f
    }

    /// Process objects the tap should list (include → the app, exclude/all → what to leave out).
    func resolveObjects() -> [AudioObjectID] {
        let procs = listProcesses()
        let me = getpid()
        switch mode {
        case "all":
            return procs.filter { $0.pid == me || $0.pid == ownerPid || $0.responsible == ownerPid }.map { $0.object }
        default:
            return procs.filter { $0.pid == rootPid || $0.responsible == rootPid }.map { $0.object }
        }
    }

    func start() {
        currentObjects = resolveObjects()
        if mode == "include" {
            desc = CATapDescription(stereoMixdownOfProcesses: currentObjects)
        } else {
            desc = CATapDescription(stereoGlobalTapButExcludeProcesses: currentObjects)
        }
        desc.uuid = UUID()
        desc.name = "Recall tap"
        desc.isPrivate = true
        desc.muteBehavior = .unmuted

        var st = AudioHardwareCreateProcessTap(desc, &tapID)
        guard st == noErr else { fail("AudioHardwareCreateProcessTap failed (\(st)) — is System Audio Recording permission granted?", code: 3) }

        // Tap stream format (float32, the device rate).
        var a = addr(kAudioTapPropertyFormat)
        var asbd = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        st = AudioObjectGetPropertyData(tapID, &a, 0, nil, &size, &asbd)
        guard st == noErr, let tf = AVAudioFormat(streamDescription: &asbd) else { fail("tap format unavailable (\(st))") }
        tapFormat = tf
        converter = AVAudioConverter(from: tf, to: outFormat)
        guard converter != nil else { fail("no converter \(tf) → \(outFormat)") }

        let sys = AudioObjectID(kAudioObjectSystemObject)
        guard let outDev = getScalar(sys, kAudioHardwarePropertyDefaultSystemOutputDevice, AudioObjectID(0)),
              let outUID = getString(outDev, kAudioDevicePropertyDeviceUID) else {
            fail("no default output device")
        }
        let aggDesc: [String: Any] = [
            kAudioAggregateDeviceNameKey: "Recall Tap",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey: outUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outUID]],
            kAudioAggregateDeviceTapListKey: [[
                kAudioSubTapDriftCompensationKey: true,
                kAudioSubTapUIDKey: desc.uuid.uuidString,
            ]],
        ]
        st = AudioHardwareCreateAggregateDevice(aggDesc as CFDictionary, &aggID)
        guard st == noErr else { fail("AudioHardwareCreateAggregateDevice failed (\(st))") }

        st = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, ioQueue) { [weak self] _, inData, _, _, _ in
            self?.handle(inData)
        }
        guard st == noErr else { fail("AudioDeviceCreateIOProcIDWithBlock failed (\(st))") }
        st = AudioDeviceStart(aggID, procID)
        guard st == noErr else { fail("AudioDeviceStart failed (\(st))", code: 3) }
        eprint("recall-audio: tap started mode=\(mode) objects=\(currentObjects.count) in=\(tf) out=\(outFormat)")
    }

    func handle(_ inData: UnsafePointer<AudioBufferList>) {
        guard let tf = tapFormat, let conv = converter,
              let inBuf = AVAudioPCMBuffer(pcmFormat: tf, bufferListNoCopy: inData, deallocator: nil) else { return }
        let ratio = outFormat.sampleRate / tf.sampleRate
        let cap = AVAudioFrameCount(Double(inBuf.frameLength) * ratio) + 64
        guard let outBuf = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return }
        var fed = false
        var err: NSError?
        conv.convert(to: outBuf, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true
            status.pointee = .haveData
            return inBuf
        }
        if let err = err { eprint("recall-audio: convert error \(err)"); return }
        let n = Int(outBuf.frameLength) * Int(outFormat.streamDescription.pointee.mBytesPerFrame)
        guard n > 0, let p = outBuf.int16ChannelData?[0] else { return }
        let data = Data(bytes: p, count: n)
        outQueue.async { [out] in
            do { try out.write(contentsOf: data) } catch { exit(0) }  // reader gone → done
        }
    }

    /// Re-resolve target processes; update the tap in place when the set changed.
    func refresh() {
        let objs = resolveObjects()
        if Set(objs) == Set(currentObjects) { return }
        if mode == "include" && objs.isEmpty { return }  // keep the last list; app paused
        currentObjects = objs
        desc.processes = objs
        var a = addr(kAudioTapPropertyDescription)
        var d: CATapDescription = desc
        let st = withUnsafeMutablePointer(to: &d) { ptr in
            AudioObjectSetPropertyData(tapID, &a, 0, nil, UInt32(MemoryLayout<CATapDescription>.size), ptr)
        }
        eprint("recall-audio: retarget objects=\(objs.count) status=\(st)")
    }

    func stop() {
        if aggID != kAudioObjectUnknown {
            AudioDeviceStop(aggID, procID)
            if let p = procID { AudioDeviceDestroyIOProcID(aggID, p) }
            AudioHardwareDestroyAggregateDevice(aggID)
            aggID = AudioObjectID(kAudioObjectUnknown)
        }
        if tapID != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(tapID)
            tapID = AudioObjectID(kAudioObjectUnknown)
        }
    }
}

func argValue(_ args: [String], _ name: String) -> String? {
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    return args[i + 1]
}

var activeTapper: Tapper?

func cmdTap(_ args: [String]) -> Never {
    let mode = argValue(args, "--mode") ?? "all"
    guard ["all", "include", "exclude"].contains(mode) else { fail("bad --mode \(mode)") }
    let pid = pid_t(argValue(args, "--pid") ?? "0") ?? 0
    if mode != "all" && pid <= 0 { fail("--pid is required for mode \(mode)") }
    let rate = Double(argValue(args, "--rate") ?? "48000") ?? 48000
    let channels = AVAudioChannelCount(argValue(args, "--channels") ?? "2") ?? 2
    let owner = pid_t(argValue(args, "--owner") ?? "\(getppid())") ?? getppid()

    let t = Tapper(mode: mode, rootPid: pid, ownerPid: owner, rate: rate, channels: channels)
    activeTapper = t
    signal(SIGPIPE, SIG_IGN)
    for sig in [SIGTERM, SIGINT] {
        signal(sig) { _ in activeTapper?.stop(); exit(0) }
    }
    t.start()

    // stdin EOF (Recall died / closed the pipe) → stop.
    Thread.detachNewThread {
        while true {
            let d = FileHandle.standardInput.availableData
            if d.isEmpty { t.stop(); exit(0) }
        }
    }
    if mode != "all" || true {
        Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { _ in t.refresh() }
    }
    RunLoop.main.run()
    exit(0)
}

// MARK: - calendar (EventKit)

func requestCalendarAccess(_ store: EKEventStore) -> Bool {
    let sem = DispatchSemaphore(value: 0)
    var ok = false
    store.requestFullAccessToEvents { granted, err in
        ok = granted
        if let err = err { eprint("recall-audio: calendar access error: \(err.localizedDescription)") }
        sem.signal()
    }
    _ = sem.wait(timeout: .now() + 120)
    return ok
}

func iso(_ d: Date) -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    f.timeZone = TimeZone(identifier: "UTC")
    return f.string(from: d)
}

func person(_ p: EKParticipant?) -> [String: String] {
    guard let p = p else { return ["name": "", "email": ""] }
    var email = p.url.absoluteString
    if email.lowercased().hasPrefix("mailto:") { email = String(email.dropFirst(7)) }
    return ["name": p.name ?? "", "email": email.removingPercentEncoding ?? email]
}

func calendarKind(_ c: EKCalendar) -> String {
    switch c.type {
    case .birthday: return "birthday"
    case .subscription: return "subscription"
    case .calDAV: return "caldav"
    case .exchange: return "exchange"
    case .local: return "local"
    @unknown default: return "other"
    }
}

/// recall-audio calendars → [{id, title, account, kind}]
/// recall-audio events --from ISO --to ISO → [{calendar_id, calendar, account, kind, uid, occurrence_key,
///                                             start, end, all_day, title, organizer, attendees, status}]
func cmdCalendar(_ sub: String, _ args: [String]) -> Never {
    let store = EKEventStore()
    guard requestCalendarAccess(store) else {
        eprint("recall-audio: calendar access denied — allow Recall in System Settings → Privacy & Security → Calendars")
        exit(3)
    }
    let cals = store.calendars(for: .event)
    if sub == "calendars" {
        printJSON(cals.map { ["id": $0.calendarIdentifier, "title": $0.title,
                              "account": $0.source?.title ?? "", "kind": calendarKind($0)] })
        exit(0)
    }
    let f = ISO8601DateFormatter()
    guard let from = argValue(args, "--from").flatMap({ f.date(from: $0) }),
          let to = argValue(args, "--to").flatMap({ f.date(from: $0) }) else { fail("--from/--to ISO dates required") }
    var out: [[String: Any]] = []
    // EventKit caps one predicate at 4 years; walk in 1-year slices.
    var cursor = from
    while cursor < to {
        let next = min(cursor.addingTimeInterval(365 * 86400), to)
        let pred = store.predicateForEvents(withStart: cursor, end: next, calendars: cals)
        for e in store.events(matching: pred) {
            guard let start = e.startDate, let end = e.endDate else { continue }
            let uid = e.calendarItemExternalIdentifier ?? e.eventIdentifier ?? UUID().uuidString
            let status: String = e.status == .canceled ? "cancelled" : (e.status == .tentative ? "tentative" : "confirmed")
            out.append([
                "calendar_id": e.calendar.calendarIdentifier,
                "calendar": e.calendar.title,
                "account": e.calendar.source?.title ?? "",
                "kind": calendarKind(e.calendar),
                "uid": uid,
                "occurrence_key": iso(e.occurrenceDate ?? start),
                "start": iso(start),
                "end": iso(end),
                "all_day": e.isAllDay,
                "title": e.title ?? "",
                "organizer": person(e.organizer)["email"] ?? "",
                "attendees": (e.attendees ?? []).map { person($0) },
                "status": status,
            ])
        }
        cursor = next
    }
    printJSON(out)
    exit(0)
}

// MARK: - main

let args = Array(CommandLine.arguments.dropFirst())
switch args.first {
case "processes": cmdProcesses()
case "screens": cmdScreens()
case "tap": cmdTap(Array(args.dropFirst()))
case "calendars", "events": cmdCalendar(args.first!, Array(args.dropFirst()))
default:
    eprint("usage: recall-audio processes | screens | calendars | events --from ISO --to ISO | tap --mode all|include|exclude [--pid N] [--rate R] [--channels C]")
    exit(2)
}
