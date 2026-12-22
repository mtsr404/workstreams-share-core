// ダッシュボードの画像を、Orca のウィンドウに重ねて、Orca のセッションの画像 (media-canvas) と同じ見た目と動きで出す。
// ダッシュボードの server.py が子として起こし、隠れて待つ。標準入力に 1 行ずつ {"base":URL,"frames":[{"src","caption"}],"at":0} を受けると出す。
// 標準入力が閉じたら (サーバーが終わったら) 終わる。画面収録・アクセシビリティの許可は使わない
import AppKit

let env = ProcessInfo.processInfo.environment
let hostName = env["ORCA_IMAGE_HOST"] ?? "Orca"      // 試しでは別のウィンドウに重ねる
let testing = env["ORCA_IMAGE_TEST"] != nil
func say(_ d: [String: Any]) { if let j = try? JSONSerialization.data(withJSONObject: d) { FileHandle.standardOutput.write(j + Data([10])) } }
func rgba(_ v: UInt32) -> NSColor { NSColor(srgbRed: CGFloat(v >> 24 & 255) / 255, green: CGFloat(v >> 16 & 255) / 255, blue: CGFloat(v >> 8 & 255) / 255, alpha: CGFloat(v & 255) / 255) }
let uiFont = NSFont(name: "HackNF-Regular", size: 12) ?? NSFont(name: "Hack Nerd Font", size: 12) ?? .systemFont(ofSize: 12, weight: .medium)

struct Host { let number: Int, frame: NSRect, pid: pid_t }
/// Orca の一番前の大きなウィンドウ。枠は画面の左下が原点
func hostWindow(_ only: Int? = nil) -> Host? {
    let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    for w in list {
        guard w[kCGWindowOwnerName as String] as? String == hostName, w[kCGWindowLayer as String] as? Int == 0,
              let b = w[kCGWindowBounds as String] as? [String: CGFloat], let n = w[kCGWindowNumber as String] as? Int, let p = w[kCGWindowOwnerPID as String] as? Int,
              only == nil || only == n, b["Width"]! > 400, b["Height"]! > 300 else { continue }
        return Host(number: n, frame: NSRect(x: b["X"]!, y: NSScreen.screens[0].frame.height - b["Y"]! - b["Height"]!, width: b["Width"]!, height: b["Height"]!), pid: pid_t(p))
    }
    return nil
}
func blurBehind(_ w: NSWindow, _ radius: Int32) {
    typealias Conn = @convention(c) () -> Int32
    typealias Blur = @convention(c) (Int32, Int32, Int32) -> Int32
    let h = UnsafeMutableRawPointer(bitPattern: -2)
    guard let a = dlsym(h, "CGSMainConnectionID"), let b = dlsym(h, "CGSSetWindowBackgroundBlurRadius") else { return }
    _ = unsafeBitCast(b, to: Blur.self)(unsafeBitCast(a, to: Conn.self)(), Int32(w.windowNumber), radius)
}
func icon(_ d: String, _ size: CGFloat) -> NSImage? {
    let s = "<svg xmlns='http://www.w3.org/2000/svg' width='\(size)' height='\(size)' viewBox='0 0 24 24' fill='none' stroke='#fafafa' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>\(d)</svg>"
    return NSImage(data: Data(s.utf8))
}
let iconX = "<path d='M18 6 6 18'/><path d='m6 6 12 12'/>", iconPrev = "<path d='m15 18-6-6 6-6'/>", iconNext = "<path d='m9 18 6-6-6-6'/>"
let iconPlus = "<circle cx='11' cy='11' r='8'/><path d='m21 21-4.35-4.35M11 8v6M8 11h6'/>", iconMinus = "<circle cx='11' cy='11' r='8'/><path d='m21 21-4.35-4.35M8 11h6'/>"
let iconPen = "<path d='M12 20h9'/><path d='M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z'/>"
let noteColor = rgba(0xf59e0bff)
let iconCopy = "<rect width='14' height='14' x='8' y='8' rx='2'/><path d='M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2'/>", iconDown = "<path d='M12 15V3'/><path d='M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4'/><path d='m7 10 5 5 5-5'/>"

final class Panel: NSPanel {
    override var canBecomeKey: Bool { true }
    override func constrainFrameRect(_ r: NSRect, to s: NSScreen?) -> NSRect { r }
}
class Flipped: NSView { override var isFlipped: Bool { true } }

final class Button: Flipped {
    var image: NSImage?, text = "", boxed = false
    var dim = false { didSet { needsDisplay = true } }
    var off = false { didSet { needsDisplay = true } }
    var act: () -> Void = {}
    private var hover = false { didSet { needsDisplay = true } }
    private var down = false
    init(_ image: NSImage?, _ tip: String, boxed: Bool = false, _ act: @escaping () -> Void) { super.init(frame: .zero); self.image = image; self.boxed = boxed; self.act = act; toolTip = tip; setAccessibilityElement(true); setAccessibilityRole(.button); setAccessibilityLabel(tip) }
    required init?(coder: NSCoder) { nil }
    override func accessibilityPerformPress() -> Bool { act(); return true }
    override func updateTrackingAreas() { trackingAreas.forEach(removeTrackingArea); addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self)) }
    override func mouseEntered(with e: NSEvent) { hover = true } ; override func mouseExited(with e: NSEvent) { hover = false }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
    override func mouseDown(with e: NSEvent) { down = true }
    override func mouseUp(with e: NSEvent) { if down, !off, bounds.contains(convert(e.locationInWindow, from: nil)) { act() }; down = false }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }
    var textSize: NSSize { (text as NSString).size(withAttributes: [.font: uiFont]) }
    override func draw(_ r: NSRect) {
        let path = NSBezierPath(roundedRect: boxed ? bounds.insetBy(dx: 0.5, dy: 0.5) : bounds, xRadius: 8, yRadius: 8)
        if boxed { rgba(hover ? 0x2c2c31f0 : 0x18181be0).setFill(); path.fill(); rgba(0xffffff1c).setStroke(); path.stroke() } else if hover && !off { rgba(0x2c2c31f0).setFill(); path.fill() }
        let a: CGFloat = off ? 0.5 : dim ? 0.35 : hover || boxed ? 1 : 0.85
        let s = image?.size ?? .zero, x = text.isEmpty ? (bounds.width - s.width) / 2 : 8
        image?.draw(in: NSRect(x: x, y: (bounds.height - s.height) / 2, width: s.width, height: s.height), from: .zero, operation: .sourceOver, fraction: a, respectFlipped: true, hints: nil)
        if !text.isEmpty { let t = textSize, w = max(28, t.width); (text as NSString).draw(at: NSPoint(x: x + s.width + 6 + (w - t.width) / 2, y: (bounds.height - t.height) / 2), withAttributes: [.font: uiFont, .foregroundColor: rgba(0xfafafaff).withAlphaComponent(a)]) }
    }
}

/// 画像・操作のバー・題。置き方の計算は Orca と同じ: 上 44・下 64 を空け、周り 20 を残して全体を収める。小さい図は広げない。図がウィンドウより大きい向きだけ動かせる
final class Stage: Flipped {
    struct Frame { let url: URL, caption: String }
    var frames: [Frame] = [], at = 0, close: () -> Void = {}
    // 注釈 (Orca の media-canvas の Annotate と同じ: 押すと点、なぞると枠。閉じるとそのチケットのコメント欄へ入る)。位置は画像の中の割合
    struct Note { var n: Int; var r: CGRect; var text: String }
    var notes: [Note] = [], annotating = false, item = "", saveDir = ""
    private var pending: Note?, drawing = false, noteLayers: [CALayer] = [], rows: [NSView] = []
    private let dragLayer = CAShapeLayer(), editor = NSTextField(), list = Flipped()
    private var annB: Button!
    private var view: (zoom: CGFloat, x: CGFloat, y: CGFloat)?, size = NSSize.zero, data = Data(), load = 0
    private var start = NSPoint.zero, last = NSPoint.zero, panning = false, moved = false, frozen: CGFloat?
    private let scrim = CALayer(), shade = CALayer(), pic = CALayer(), dock = Flipped(), title = NSTextField(labelWithString: ""), count = NSTextField(labelWithString: ""), note = NSTextField(labelWithString: "")
    private var prev: Button!, next: Button!, fitB: Button!, copyB: Button!, downB: Button!, closeB: Button!

    override init(frame: NSRect) {
        super.init(frame: frame); wantsLayer = true
        scrim.backgroundColor = rgba(0x08080aad).cgColor
        shade.backgroundColor = NSColor.black.cgColor; shade.cornerRadius = 8; shade.shadowColor = NSColor.black.cgColor; shade.shadowOpacity = 0.18; shade.shadowRadius = 12; shade.shadowOffset = CGSize(width: 0, height: 10)
        pic.cornerRadius = 8; pic.masksToBounds = true; pic.minificationFilter = .trilinear; pic.borderColor = rgba(0xffffff1a).cgColor; pic.borderWidth = 0
        [scrim, shade, pic].forEach { $0.actions = ["bounds": NSNull(), "position": NSNull(), "contents": NSNull(), "frame": NSNull()]; layer!.addSublayer($0) }
        dock.wantsLayer = true; dock.layer!.backgroundColor = rgba(0x18181be0).cgColor; dock.layer!.cornerRadius = 14; dock.layer!.borderWidth = 1; dock.layer!.borderColor = rgba(0xffffff1c).cgColor
        prev = Button(icon(iconPrev, 16), "前の画像") { [unowned self] in go(-1) }; next = Button(icon(iconNext, 16), "次の画像") { [unowned self] in go(1) }
        fitB = Button(icon(iconPlus, 14), "拡大") { [unowned self] in if view != nil { view = nil; layoutAll() } else { zoom(to: (fit * 100).rounded() == 100 ? 2 : 1 / fit, at: mid) } }
        copyB = Button(icon(iconCopy, 14), "画像をコピー") { [unowned self] in copyImage() }; downB = Button(icon(iconDown, 14), "ダウンロード") { [unowned self] in download() }
        closeB = Button(icon(iconX, 14), "閉じる", boxed: true) { [unowned self] in close() }
        for l in [title, count, note] { l.font = uiFont; l.textColor = rgba(0xf5f5f5cc); l.lineBreakMode = .byTruncatingTail }
        count.alignment = .center; count.textColor = rgba(0xfafafad9)
        note.wantsLayer = true; note.textColor = rgba(0xfafafaff); note.alignment = .center; note.drawsBackground = true; note.backgroundColor = rgba(0x171717ff); note.isHidden = true
        annB = Button(icon(iconPen, 14), "注釈") { [unowned self] in annotating.toggle(); if !annotating { commitPending() }; layoutAll() }
        [prev!, count, next!, fitB!, annB!, copyB!, downB!].forEach(dock.addSubview)
        dragLayer.strokeColor = noteColor.cgColor; dragLayer.fillColor = noteColor.withAlphaComponent(0.12).cgColor; dragLayer.lineWidth = 2; dragLayer.actions = ["path": NSNull()]; layer!.addSublayer(dragLayer)
        editor.font = .systemFont(ofSize: 13); editor.placeholderString = "注釈を書いて Enter"; editor.isHidden = true; editor.target = self; editor.action = #selector(editorDone); editor.focusRingType = .none
        editor.wantsLayer = true; editor.layer?.cornerRadius = 6; editor.backgroundColor = rgba(0xfafafaff); editor.isBordered = true; editor.bezelStyle = .roundedBezel
        list.wantsLayer = true; list.layer!.backgroundColor = rgba(0x18181bf0).cgColor; list.layer!.cornerRadius = 12; list.layer!.borderWidth = 1; list.layer!.borderColor = rgba(0xffffff1c).cgColor; list.isHidden = true
        [title, dock, closeB!, note, list, editor].forEach(addSubview)
    }
    required init?(coder: NSCoder) { nil }
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
    override func setFrameSize(_ s: NSSize) { super.setFrameSize(s); layoutAll() }

    // ---- 置き方 ----
    private var W: CGFloat { bounds.width } ; private var H: CGFloat { bounds.height }
    private var mid: NSPoint { NSPoint(x: W / 2, y: H / 2) }
    private var fit: CGFloat { guard size.width > 0 else { return 1 }; let h = H - 108 > 0 ? H - 108 : H; return min(1, (W - 2 * min(20, W / 4)) / size.width, (h - 2 * min(20, h / 4)) / size.height) }
    private func keep(_ p: CGFloat, _ t: CGFloat, _ n: CGFloat, _ a: CGFloat, _ b: CGFloat) -> CGFloat { t <= n - a - b ? (t + b - a) / 2 : min(t - n / 2 + b, max(n / 2 - a, p)) }
    private func hold(_ v: (zoom: CGFloat, x: CGFloat, y: CGFloat)) -> (zoom: CGFloat, x: CGFloat, y: CGFloat) { let k = fit * v.zoom; return (v.zoom, keep(v.x, size.width, W / k, 0, 0), keep(v.y, size.height, H / k, 44 / k, 64 / k)) }
    private var now: (zoom: CGFloat, x: CGFloat, y: CGFloat) { hold(view ?? (1, size.width / 2, size.height / 2)) }
    private var atFit: Bool { view == nil || abs(now.zoom - 1) < 0.001 }
    private var clickZoom: CGFloat { abs(fit - 1) < 0.001 ? 2 : 1 / fit }
    var box: NSRect { let v = now, k = fit * v.zoom; return NSRect(x: W / 2 - v.x * k, y: H / 2 - v.y * k, width: size.width * k, height: size.height * k) }
    func zoom(to z0: CGFloat, at p: NSPoint) {
        let v = now, z = min(max(8, 1 / fit), max(min(0.25, 1 / fit), z0)), a = fit * v.zoom, b = fit * z, dx = p.x - W / 2, dy = p.y - H / 2
        view = hold((z, v.x + dx / a - dx / b, v.y + dy / a - dy / b)); layoutAll()
    }
    func pan(_ dx: CGFloat, _ dy: CGFloat) { let v = now, k = fit * v.zoom; view = hold((v.zoom, v.x - dx / k, v.y - dy / k)); layoutAll() }
    func layoutAll() {
        CATransaction.begin(); CATransaction.setDisableActions(true); defer { CATransaction.commit() }
        scrim.frame = bounds
        // Orca の左上の丸 3 つは、手本と同じくそのまま見せる (そこだけ穴を開ける)
        let hole = CAShapeLayer(), path = CGMutablePath(); path.addRoundedRect(in: bounds, cornerWidth: min(10, W / 2), cornerHeight: min(10, H / 2))
        if hostName == "Orca" { for x in [22.0, 42.0, 62.0] { path.addEllipse(in: CGRect(x: x - 7, y: 19 - 7, width: 14, height: 14)) } }
        hole.path = path; hole.fillRule = .evenOdd; scrim.mask = hole
        title.frame = NSRect(x: 88, y: 14, width: max(0, W - 88 - 60), height: 16); closeB.frame = NSRect(x: W - 44, y: 6, width: 32, height: 32)
        guard size.width > 0 else { return }
        let b = box; pic.frame = b; shade.frame = b.insetBy(dx: -1, dy: -1); shade.backgroundColor = rgba(0xffffff1a).cgColor; shade.shadowPath = CGPath(roundedRect: CGRect(origin: .zero, size: shade.bounds.size), cornerWidth: 8, cornerHeight: 8, transform: nil)
        let z = now.zoom
        fitB.text = view == nil ? "全体表示" : "\(Int((fit * z * 100).rounded()))%"; fitB.image = icon(view == nil || z < 0.999 ? iconPlus : iconMinus, 14); fitB.toolTip = view == nil ? "拡大" : "全体表示"; fitB.off = view == nil && z >= max(8, 1 / fit); fitB.needsDisplay = true
        var x: CGFloat = 5
        func put(_ v: NSView, _ w: CGFloat, _ h: CGFloat = 28) { v.frame = NSRect(x: x, y: (38 - h) / 2, width: w, height: h); x += w + 4 }
        let many = frames.count > 1; [prev, next, count].forEach { $0!.isHidden = !many }
        if many { put(prev, 28); put(count, max(36, count.intrinsicContentSize.width + 8), 16); put(next, 28) }
        put(fitB, 8 + 14 + 6 + max(28, fitB.textSize.width) + 8)
        annB.isHidden = item.isEmpty; annB.text = annotating ? "完了" : "注釈"; annB.toolTip = annotating ? "注釈を終える" : "押すと点、なぞると枠で注釈を付ける"; annB.needsDisplay = true
        if !item.isEmpty { put(annB, 8 + 14 + 6 + max(28, annB.textSize.width) + 8) }
        put(copyB, 28); put(downB, 28)
        layoutNotes(b)
        let dw = x + 1, top = min(H - 54, frozen ?? max(48, (b.maxY + 16).rounded()))
        dock.frame = NSRect(x: ((W - dw) / 2).rounded(), y: top, width: dw, height: 38)
        let s = note.intrinsicContentSize; note.frame = NSRect(x: W - s.width - 40, y: H - 46, width: s.width + 24, height: 24)
        window?.invalidateCursorRects(for: self)
    }
    // ---- 画像 ----
    func show(_ i: Int, step: Bool, done: @escaping (Bool) -> Void = { _ in }) {
        at = i; load += 1; let mine = load, f = frames[i]
        URLSession.shared.dataTask(with: URLRequest(url: f.url, timeoutInterval: 3)) { d, r, _ in
            let img = d.flatMap { CGImageSourceCreateWithData($0 as CFData, nil) }.flatMap { CGImageSourceCreateImageAtIndex($0, 0, [kCGImageSourceShouldCacheImmediately: true] as CFDictionary) }
            DispatchQueue.main.async { [self] in
                guard mine == load else { return }
                guard let img, let d, (r as? HTTPURLResponse)?.statusCode ?? 200 == 200 else { done(false); return }
                data = d; size = NSSize(width: img.width, height: img.height); view = nil; pic.contents = img
                let name = f.caption.isEmpty ? fileName(f.url) : f.caption
                title.stringValue = name; title.toolTip = name; count.stringValue = "\(i + 1) / \(frames.count)"; prev.dim = i == 0; next.dim = i == frames.count - 1
                if step && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion { let a = CABasicAnimation(keyPath: "opacity"); a.fromValue = 0.28; a.duration = 0.12; a.timingFunction = CAMediaTimingFunction(name: .easeOut); pic.add(a, forKey: "step") }
                layoutAll(); done(true)
            }
        }.resume()
    }
    /// 隠れている間は絵を持たない
    func clear() { load += 1; pic.contents = nil; data = Data(); size = .zero; view = nil; frozen = nil; frames = []; note.isHidden = true; notes = []; pending = nil; annotating = false; item = ""; editor.isHidden = true }
    func go(_ d: Int) {
        if !notes.isEmpty || pending != nil { return tell("注釈を閉じるか消すと、ほかの画像へ移れます") }  // Orca と同じ (stepBlocked)
        let i = at + d; if frames.indices.contains(i) { show(i, step: true) }
    }
    // ---- 注釈 ----
    private func toView(_ r: CGRect, _ b: NSRect) -> NSRect { NSRect(x: b.minX + r.minX * b.width, y: b.minY + r.minY * b.height, width: r.width * b.width, height: r.height * b.height) }
    private func mark(_ r: CGRect, _ b: NSRect) -> CGPath { let v = toView(r, b); return r.width == 0 ? CGPath(ellipseIn: CGRect(x: v.minX - 7, y: v.minY - 7, width: 14, height: 14), transform: nil) : CGPath(roundedRect: v, cornerWidth: 3, cornerHeight: 3, transform: nil) }
    private func layoutNotes(_ b: NSRect) {
        noteLayers.forEach { $0.removeFromSuperlayer() }; noteLayers = []
        for n in notes + (pending.map { [$0] } ?? []) {
            let s = CAShapeLayer(); s.path = mark(n.r, b); s.strokeColor = noteColor.cgColor; s.lineWidth = 2; s.fillColor = noteColor.withAlphaComponent(n.r.width == 0 ? 0.9 : 0.1).cgColor
            let v = toView(n.r, b), t = CATextLayer(); t.string = "\(n.n)"; t.fontSize = 11; t.alignmentMode = .center; t.foregroundColor = NSColor.black.cgColor; t.backgroundColor = noteColor.cgColor; t.cornerRadius = 9
            t.contentsScale = window?.backingScaleFactor ?? 2; t.frame = CGRect(x: (n.r.width == 0 ? v.minX + 8 : v.minX - 9), y: v.minY - 9, width: 18, height: 18)
            [s, t].forEach { $0.actions = ["position": NSNull(), "bounds": NSNull(), "path": NSNull()]; layer!.addSublayer($0); noteLayers.append($0) }
        }
        if let p = pending { let v = toView(p.r, b); editor.frame = NSRect(x: min(max(8, v.minX), W - 268), y: min(v.maxY + 10, H - 40), width: 260, height: 26) }
        // 右の欄に一覧 (番号・文・消す)
        rows.forEach { $0.removeFromSuperview() }; rows = []
        list.isHidden = notes.isEmpty
        var y: CGFloat = 10
        let head = NSTextField(labelWithString: "注釈 \(notes.count) 件 (閉じるとコメント欄に入る)"); head.font = uiFont; head.textColor = rgba(0xfafafab3); head.frame = NSRect(x: 12, y: y, width: 236, height: 16); list.addSubview(head); rows.append(head); y += 24
        for n in notes {
            let l = NSTextField(wrappingLabelWithString: "\(n.n). \(n.text)"); l.font = .systemFont(ofSize: 13); l.textColor = rgba(0xfafafaff); l.preferredMaxLayoutWidth = 200
            let h = max(20, l.sizeThatFits(NSSize(width: 200, height: 400)).height); l.frame = NSRect(x: 12, y: y, width: 200, height: h)
            let x = Button(icon(iconX, 12), "注釈 \(n.n) を消す") { [unowned self] in notes.removeAll { $0.n == n.n }; for i in notes.indices { notes[i].n = i + 1 }; layoutAll() }
            x.frame = NSRect(x: 220, y: y - 2, width: 24, height: 24); [l, x].forEach { list.addSubview($0); rows.append($0) }; y += h + 8
        }
        list.frame = NSRect(x: W - 276, y: 52, width: 260, height: min(y + 4, H - 140))
    }
    private func commitPending() {
        guard var p = pending else { return }
        p.text = editor.stringValue.trimmingCharacters(in: .whitespacesAndNewlines); pending = nil; editor.isHidden = true; editor.stringValue = ""
        if !p.text.isEmpty { notes.append(p) }
        window?.makeFirstResponder(self); layoutAll()
    }
    @objc private func editorDone() { commitPending() }
    override func cancelOperation(_ s: Any?) { if pending != nil { pending = nil; editor.isHidden = true; editor.stringValue = ""; window?.makeFirstResponder(self); layoutAll() } else { close() } }
    /// 閉じるとき: 書きかけも足し、書き込みを入れた画像を書き出して、コメント欄に入れる内容を返す。注釈が無ければ nil
    func exportNotes() -> [String: Any]? {
        if pending != nil { commitPending() }
        guard !notes.isEmpty, !item.isEmpty, let src = CGImageSourceCreateWithData(data as CFData, nil), let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return nil }
        let w = CGFloat(img.width), h = CGFloat(img.height), lw = max(3, min(w, h) / 250), rad = max(12, min(w, h) / 45)
        var png = ""
        if let c = CGContext(data: nil, width: img.width, height: img.height, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) {
            c.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h)); c.setStrokeColor(noteColor.cgColor); c.setLineWidth(lw)
            for n in notes {
                let r = CGRect(x: n.r.minX * w, y: (1 - n.r.minY - n.r.height) * h, width: n.r.width * w, height: n.r.height * h)
                if n.r.width > 0 { c.stroke(r) }
                let ctr = CGPoint(x: n.r.width > 0 ? r.minX : r.minX, y: n.r.width > 0 ? r.maxY : r.minY); c.setFillColor(noteColor.cgColor); c.fillEllipse(in: CGRect(x: ctr.x - rad, y: ctr.y - rad, width: 2 * rad, height: 2 * rad))
                let s = NSAttributedString(string: "\(n.n)", attributes: [.font: NSFont.boldSystemFont(ofSize: rad * 1.2), .foregroundColor: NSColor.black]), line = CTLineCreateWithAttributedString(s), bw = CTLineGetTypographicBounds(line, nil, nil, nil)
                c.textPosition = CGPoint(x: ctr.x - CGFloat(bw) / 2, y: ctr.y - rad * 0.42); CTLineDraw(line, c)
            }
            if let out = c.makeImage(), !saveDir.isEmpty {
                let f = DateFormatter(); f.dateFormat = "yyyyMMdd-HHmmss"
                let to = URL(fileURLWithPath: saveDir).appendingPathComponent("\(item)-\(f.string(from: Date())).png")
                try? FileManager.default.createDirectory(at: to.deletingLastPathComponent(), withIntermediateDirectories: true)
                if let dst = CGImageDestinationCreateWithURL(to as CFURL, "public.png" as CFString, 1, nil) { CGImageDestinationAddImage(dst, out, nil); if CGImageDestinationFinalize(dst) { png = to.path } }
            }
        }
        let f = frames[at]
        return ["notes": notes.map { ["n": $0.n, "text": $0.text] }, "item": item, "png": png, "caption": f.caption.isEmpty ? fileName(f.url) : f.caption]
    }
    private func fileName(_ u: URL) -> String { URL(fileURLWithPath: URLComponents(url: u, resolvingAgainstBaseURL: true)?.queryItems?.first { $0.name == "path" }?.value ?? u.path).lastPathComponent }
    private func tell(_ s: String) { note.stringValue = s; note.isHidden = false; layoutAll(); DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { self.note.isHidden = true } }
    private func copyImage() {
        guard let rep = NSBitmapImageRep(data: data), let png = rep.representation(using: .png, properties: [:]) else { return tell("画像をコピーできませんでした") }
        NSPasteboard.general.clearContents(); NSPasteboard.general.setData(png, forType: .png); tell("PNG としてコピーしました")
    }
    private func download() {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0], n = fileName(frames[at].url) as NSString
        var to = dir.appendingPathComponent(n as String), k = 1
        while FileManager.default.fileExists(atPath: to.path) { to = dir.appendingPathComponent("\(n.deletingPathExtension) (\(k)).\(n.pathExtension)"); k += 1 }
        do { try data.write(to: to); tell("ダウンロードしました") } catch { tell("ダウンロードできませんでした") }
    }
    // ---- 操作 ----
    private func at(_ e: NSEvent) -> NSPoint { convert(e.locationInWindow, from: nil) }
    override func mouseDown(with e: NSEvent) {
        start = at(e); last = start; moved = false
        if pending != nil { commitPending() }
        drawing = annotating && box.contains(start) && !e.modifierFlags.contains(.option); panning = !drawing && (e.modifierFlags.contains(.option) || !atFit)
    }
    override func mouseDragged(with e: NSEvent) {
        let p = at(e); if hypot(p.x - start.x, p.y - start.y) >= 4 { moved = true }
        if drawing { let b = box, q = NSPoint(x: min(max(p.x, b.minX), b.maxX), y: min(max(p.y, b.minY), b.maxY)); dragLayer.path = moved ? CGPath(rect: NSRect(x: min(start.x, q.x), y: min(start.y, q.y), width: abs(q.x - start.x), height: abs(q.y - start.y)), transform: nil) : nil }
        else if panning { NSCursor.closedHand.set(); pan(p.x - last.x, p.y - last.y) }; last = p
    }
    override func mouseUp(with e: NSEvent) {
        defer { window?.invalidateCursorRects(for: self) }
        if drawing {
            drawing = false; dragLayer.path = nil
            let b = box, p = at(e), q = NSPoint(x: min(max(p.x, b.minX), b.maxX), y: min(max(p.y, b.minY), b.maxY))
            let r = moved ? NSRect(x: (min(start.x, q.x) - b.minX) / b.width, y: (min(start.y, q.y) - b.minY) / b.height, width: abs(q.x - start.x) / b.width, height: abs(q.y - start.y) / b.height)
                          : NSRect(x: (start.x - b.minX) / b.width, y: (start.y - b.minY) / b.height, width: 0, height: 0)
            pending = Note(n: notes.count + 1, r: r, text: ""); editor.stringValue = ""; editor.isHidden = false; layoutAll(); window?.makeFirstResponder(editor); return
        }
        if moved || e.modifierFlags.contains(.option) { return }
        let p = at(e); if !box.contains(p) { if !list.frame.contains(p) { close() } } else if annotating { } else if atFit { zoom(to: clickZoom, at: p) } else { view = nil; layoutAll() }
    }
    override func scrollWheel(with e: NSEvent) {
        let u: CGFloat = e.hasPreciseScrollingDeltas ? 1 : 16
        if e.modifierFlags.contains(.command) || e.modifierFlags.contains(.control) { zoom(to: now.zoom * exp(max(-100, min(100, e.scrollingDeltaY * u)) / 150), at: at(e)) } else { pan(e.scrollingDeltaX * u, e.scrollingDeltaY * u) }
    }
    override func magnify(with e: NSEvent) { zoom(to: now.zoom * (1 + e.magnification), at: at(e)) }
    override func keyDown(with e: NSEvent) {
        if e.keyCode == 53 { cancelOperation(nil); return }
        if !e.modifierFlags.intersection([.command, .control, .option]).isEmpty { return }
        let arrow: [UInt16: (CGFloat, CGFloat)] = [123: (-1, 0), 124: (1, 0), 126: (0, -1), 125: (0, 1)], s: CGFloat = e.modifierFlags.contains(.shift) ? 300 : 60
        if let a = arrow[e.keyCode], view != nil { pan(-a.0 * s, -a.1 * s) } else if e.keyCode == 123 { go(-1) } else if e.keyCode == 124 { go(1) }
        else { switch e.charactersIgnoringModifiers { case "+", "=", ";": zoom(to: now.zoom * 1.25, at: mid); case "-": zoom(to: now.zoom / 1.25, at: mid); case "0": view = nil; layoutAll(); default: break } }
    }
    override func updateTrackingAreas() { trackingAreas.forEach(removeTrackingArea); addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseMoved, .activeAlways, .inVisibleRect], owner: self)) }
    // バーに指を載せている間に図の大きさが変わっても、バーを動かさない
    override func mouseMoved(with e: NSEvent) { let inside = dock.frame.contains(at(e)); if inside && frozen == nil { frozen = dock.frame.minY } else if !inside && frozen != nil { frozen = nil; layoutAll() } }
    override func resetCursorRects() { guard size.width > 0 else { return }; addCursorRect(box.intersection(bounds), cursor: (atFit ? clickZoom : 1) > now.zoom ? NSCursor(image: NSImage(systemSymbolName: "plus.magnifyingglass", accessibilityDescription: nil)!, hotSpot: NSPoint(x: 8, y: 8)) : NSCursor(image: NSImage(systemSymbolName: "minus.magnifyingglass", accessibilityDescription: nil)!, hotSpot: NSPoint(x: 8, y: 8))); [closeB, dock, list].forEach { addCursorRect($0!.frame, cursor: .arrow) }; if annotating { addCursorRect(box.intersection(bounds), cursor: .crosshair) } }
    var state: [String: Any] { let b = box; return ["pic": [b.minX, b.minY, b.width, b.height].map { Double(($0 * 10).rounded() / 10) }, "dock": [dock.frame.minX, dock.frame.minY, dock.frame.width].map { Double($0) }, "fit": fitB.text, "title": title.stringValue, "at": at, "notes": notes.count, "annotating": annotating, "editing": pending != nil] }
}

final class App: NSObject, NSApplicationDelegate {
    var panel: Panel?, stage: Stage!, host: Host?, timer: Timer?, open = false, closing = false, current = 0
    func applicationDidFinishLaunching(_ n: Notification) {
        let nc = NSWorkspace.shared.notificationCenter
        nc.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] n in
            let a = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            if let self, self.open, a?.processIdentifier != self.host?.pid, a?.processIdentifier != getpid() { self.close(now: true, "app") }
        }
        nc.addObserver(forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main) { [weak self] _ in self?.close(now: true, "space") }
        Thread { while let l = readLine() { DispatchQueue.main.async { self.take(l) } }; exit(0) }.start()  // サーバーが終わると標準入力が閉じる
        // 1 回目から速く出るよう、字・図形・通信の部品を先に読み込んで捨てる (ウィンドウは出さない)
        DispatchQueue.main.async { self.make(NSRect(x: 0, y: 0, width: 800, height: 600)); self.stage.frames = [Stage.Frame(url: URL(fileURLWithPath: "/"), caption: "")]; _ = self.stage.bitmapImageRepForCachingDisplay(in: self.stage.bounds).map { self.stage.cacheDisplay(in: self.stage.bounds, to: $0) }; self.finish(); _ = URLSession.shared; say(["up": true]) }
    }
    func take(_ line: String) {
        guard let d = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any] else { return say(["error": "読めない"]) }
        if testing, let t = d["test"] as? [String: Any] { return test(t) }
        if let c = d["cancel"] as? Int { if c == current, stage != nil { finish() }; return }  // サーバーが待ち切れずタブの中で出したので、後から重ねない
        guard let base = (d["base"] as? String).flatMap(URL.init), let rows = d["frames"] as? [[String: Any]], !rows.isEmpty, let h = hostWindow() else { return say(["error": "出せない", "id": d["id"] ?? 0]) }
        let f = rows.compactMap { r in (r["src"] as? String).flatMap { URL(string: $0, relativeTo: base)?.absoluteURL }.map { Stage.Frame(url: $0, caption: r["caption"] as? String ?? "") } }
        guard f.count == rows.count else { return say(["error": "画像の場所が読めない", "id": d["id"] ?? 0]) }
        finish()
        let t0 = Date(), id = d["id"] as? Int ?? 0; current = id
        host = h; make(h.frame); stage.frames = f; stage.item = d["item"] as? String ?? ""; stage.saveDir = d["save"] as? String ?? ""
        stage.show(min(max(0, d["at"] as? Int ?? 0), f.count - 1), step: false) { [self] ok in
            if ok, env["ORCA_IMAGE_DRY"] != nil { let ms = Int(Date().timeIntervalSince(t0) * 1000); finish(); return say(["shown": true, "id": id, "ms": ms]) }  // 試し: 画面に出さずに時間だけ測る
            guard ok, let h = hostWindow(h.number) else { finish(); return say(["error": "画像を読めない", "id": id]) }
            open = true; closing = false; panel!.setFrame(h.frame, display: true); panel!.alphaValue = 0
            panel!.order(.above, relativeTo: h.number); blurBehind(panel!, 24); panel!.makeKeyAndOrderFront(nil); panel!.makeFirstResponder(stage); fade(1)
            // 出ている間だけ、Orca のウィンドウの動きに合わせる。ウィンドウが無くなったら閉じる
            timer = Timer.scheduledTimer(withTimeInterval: 1 / 30, repeats: true) { [weak self] _ in
                guard let self, let p = self.panel, let a = self.host else { return }
                guard let w = hostWindow(a.number) else { return self.close(now: true, "gone") }
                if w.frame != p.frame { p.setFrame(w.frame, display: true) }
            }
            RunLoop.main.add(timer!, forMode: .common)
            say(["shown": true, "id": id, "ms": Int(Date().timeIntervalSince(t0) * 1000)])
        }
    }
    func make(_ frame: NSRect) {
        if panel != nil { return }
        let p = Panel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        p.isOpaque = false; p.backgroundColor = .clear; p.hasShadow = false; p.isFloatingPanel = true; p.hidesOnDeactivate = false; p.isReleasedWhenClosed = false; p.animationBehavior = .none
        p.collectionBehavior = [.fullScreenAuxiliary, .moveToActiveSpace, .transient, .ignoresCycle]; p.isExcludedFromWindowsMenu = true; p.acceptsMouseMovedEvents = true
        stage = Stage(frame: NSRect(origin: .zero, size: frame.size)); stage.autoresizingMask = [.width, .height]; stage.close = { [weak self] in self?.close(now: false, "user") }
        p.contentView = stage; panel = p
    }
    func fade(_ to: CGFloat, _ done: @escaping () -> Void = {}) { NSAnimationContext.runAnimationGroup({ x in x.duration = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.15; x.timingFunction = CAMediaTimingFunction(name: .default); panel?.animator().alphaValue = to }, completionHandler: done) }
    func close(now: Bool, _ why: String) {
        guard open, !closing else { return }; closing = true
        if var n = stage?.exportNotes() { n["id"] = current; say(["notes": n]) }  // 閉じ方を問わず、付けた注釈は落とさない
        say(["closed": why])
        if now { finish() } else { fade(0) { if self.closing { self.finish() } } }
    }
    /// ウィンドウごと捨てて、待つ間のメモリを小さくする
    func finish() { timer?.invalidate(); timer = nil; open = false; closing = false; stage?.clear(); panel?.orderOut(nil); panel?.contentView = nil; panel?.close(); panel = nil; stage = nil; host = nil; URLCache.shared.removeAllCachedResponses() }

    /// 試し (ORCA_IMAGE_TEST があるときだけ): 操作をウィンドウに流し、今の置き方を返す
    func test(_ t: [String: Any]) {
        if let p = panel, open {
            func ev(_ k: NSEvent.EventType, _ x: Double, _ y: Double) -> NSEvent { NSEvent.mouseEvent(with: k, location: NSPoint(x: x, y: p.frame.height - y), modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: p.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: 1)! }
            if let c = t["click"] as? [Double] { p.sendEvent(ev(.leftMouseDown, c[0], c[1])); p.sendEvent(ev(.leftMouseUp, c[0], c[1])) }
            if let c = t["drag"] as? [Double] { p.sendEvent(ev(.leftMouseDown, c[0], c[1])); for i in 1...5 { p.sendEvent(ev(.leftMouseDragged, c[0] + (c[2] - c[0]) * Double(i) / 5, c[1] + (c[3] - c[1]) * Double(i) / 5)) }; p.sendEvent(ev(.leftMouseUp, c[2], c[3])) }
            if let k = t["key"] as? Int, let e = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: p.windowNumber, context: nil, characters: t["char"] as? String ?? "", charactersIgnoringModifiers: t["char"] as? String ?? "", isARepeat: false, keyCode: UInt16(k)) { p.sendEvent(e) }
            if let s = t["scroll"] as? [Double], let c = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: Int32(s[1]), wheel2: Int32(s[0]), wheel3: 0) { if t["cmd"] != nil { c.flags = .maskCommand }; if let e = NSEvent(cgEvent: c) { stage.scrollWheel(with: e) } }
            if let m = t["pinch"] as? [Double] { stage.zoom(to: CGFloat(m[0]), at: NSPoint(x: m[1], y: m[2])) }
            if let x = t["annotateButton"] as? Bool, x { stage.annotating.toggle(); stage.layoutAll() }
            if let s = t["snap"] as? String, let v = p.contentView, let r = v.bitmapImageRepForCachingDisplay(in: v.bounds) { v.cacheDisplay(in: v.bounds, to: r); try? r.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: s)) }
            if let s = t["type"] as? String, let f = p.firstResponder as? NSTextView { f.insertText(s, replacementRange: NSRange(location: NSNotFound, length: 0)); f.doCommand(by: #selector(NSResponder.insertNewline(_:))) }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [self] in
            var r: [String: Any] = ["open": open, "key": panel?.isKeyWindow ?? false, "front": NSWorkspace.shared.frontmostApplication?.localizedName ?? "", "windows": NSApp.windows.filter { $0.isVisible }.count]
            if open, let p = panel { r["stage"] = stage.state; r["frame"] = [p.frame.minX, p.frame.minY, p.frame.width, p.frame.height].map { Double($0) } }
            say(r)
        }
    }
}
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = App()
app.delegate = delegate
app.run()
