#!/usr/bin/env swift
// ocr_price_words.swift: read the text inside App Store screenshots with Apple
// Vision and flag price words (guideline 2.3.7) and other risky wording.
// Reviewers read the text inside screenshots, and captions are metadata.
// Run it on what is actually uploaded (asc_preflight.py --download-shots DIR)
// or on your final renders, not on the screenshot plan.
//
// usage: swift ocr_price_words.swift [options] <image|folder>...
//   --band F          top and bottom fraction treated as caption bands, between 0
//                     and 0.5 (default 0.2); hits are labeled by region
//   --forbid TERM     extra term to FAIL on (private names, competitor names); repeatable
//   --forbid-file F   one term per line
//   --allow REGEX     exempt a phrase after a human decision ("price a job"); repeatable
//   --dashes          also FAIL on spaced dashes and ellipses (Vision reads an em dash
//                     as "-", so unspaced dashes cannot be detected from pixels)
//   --lang CODE       recognition language, repeatable (default en-US)
//   --text            print every recognized line, not only flagged ones
// Exit: 0 no FAIL, 1 at least one FAIL, 2 bad arguments, no images found, or an
// unreadable image or --forbid-file.
// macOS 13+ (Vision text recognition). No dependencies.
import Foundation
import ImageIO
import Vision

struct Rule {
    let regex: NSRegularExpression
    let level: String
    let label: String
}

func rx(_ pattern: String) -> NSRegularExpression {
    // Patterns are constants below or user input; a bad user pattern is reported, not crashed on.
    do { return try NSRegularExpression(pattern: pattern, options: [.caseInsensitive]) } catch {
        FileHandle.standardError.write("bad regex: \(pattern)\n".data(using: .utf8)!)
        exit(2)
    }
}

let fail = "FAIL", warn = "WARN"
var rules: [Rule] = [
    // "free" on its own; hyphenated compounds ("distraction-free") and "free up" only WARN.
    Rule(regex: rx(#"(?<![\w-])free(?![\w-])(?!\s+up\b)"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\b(cost|charge|fee|payment|subscription)-free\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\bfree-(to-(play|use|download)|of-charge|trial)\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\b(?!(cost|charge|fee|payment|subscription)-free\b)\w+-free\b|\bfree-(?!(to-(play|use|download)|of-charge|trial)\b)\w+|\bfree\s+up\b"#),
         level: warn, label: "price word? -free compound, function word or price claim"),
    Rule(regex: rx(#"\bfreemium\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\bno[\s-]cost\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\bdiscount(s|ed)?\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\bcheap(er|est)?\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"[$\x{20AC}\x{00A3}\x{00A5}]\s?\d+([.,]\d+)?"#), level: fail, label: "price shown (2.3.7)"),
    Rule(regex: rx(#"\b\d+\s?%\s?off\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\bno\s(subscriptions?|iaps?|in-app\spurchases?)\b"#), level: fail, label: "price word (2.3.7)"),
    Rule(regex: rx(#"\b(gratis|gratuit|gratuite|gratuito|gratuita|kostenlos|gr\x{00E1}tis)\b"#), level: fail, label: "price word, localized (2.3.7)"),
    Rule(regex: rx(#"\bpric(e|es|ed|ing)\b"#), level: warn, label: "price word? function word or price claim"),
    Rule(regex: rx(#"\bsales?\b"#), level: warn, label: "price word? function word or price claim"),
    Rule(regex: rx(#"\bdeals?\b"#), level: warn, label: "price word? function word or price claim"),
    Rule(regex: rx(#"\bunlimited\b"#), level: warn, label: "price-adjacent wording"),
    Rule(regex: rx(#"\bforever\b"#), level: warn, label: "price-adjacent wording"),
    Rule(regex: rx(#"\bnothing(\s+is)?\s+locked\b"#), level: warn, label: "price-adjacent wording"),
    Rule(regex: rx(#"\bnever\s+capped\b"#), level: warn, label: "price-adjacent wording"),
    Rule(regex: rx(#"\btrials?\b"#), level: warn, label: "trial claim: must exist in App Store Connect for every territory"),
    Rule(regex: rx(#"(\bbest\b|#1\b|\bnumber one\b)"#), level: warn, label: "unprovable claim"),
]

var band = 0.2
var allow: [NSRegularExpression] = []
var languages: [String] = []
var printAll = false
var inputs: [String] = []
var args = Array(CommandLine.arguments.dropFirst())

func usage() -> Never {
    print("usage: swift ocr_price_words.swift [--band F] [--forbid TERM] [--forbid-file F] [--allow REGEX] [--dashes] [--lang CODE] [--text] <image|folder>...")
    exit(2)
}
func addForbidden(_ term: String) {
    let t = term.trimmingCharacters(in: .whitespaces)
    guard !t.isEmpty else { return }
    rules.append(Rule(regex: rx("(?<!\\w)" + NSRegularExpression.escapedPattern(for: t) + "(?!\\w)"), level: fail, label: "forbidden term"))
}

while !args.isEmpty {
    let a = args.removeFirst()
    func value() -> String { if args.isEmpty { usage() }; return args.removeFirst() }
    switch a {
    case "--band":
        guard let b = Double(value()), b > 0, b < 0.5 else { usage() }
        band = b
    case "--forbid": addForbidden(value())
    case "--forbid-file":
        let path = value()
        do {
            let text = try String(contentsOfFile: path, encoding: .utf8)
            text.split(separator: "\n").filter { !$0.hasPrefix("#") }.forEach { addForbidden(String($0)) }
        } catch {
            print("cannot read forbid file: \(path)")
            exit(2)
        }
    case "--allow": allow.append(rx(value()))
    case "--dashes":
        // Vision reports an em or en dash as "-" and an ellipsis character as "...",
        // so the real characters rarely come back. Flag what it does return: a
        // spaced hyphen (how a spaced dash reads) and three dots. An unspaced
        // em dash reads like a hyphenated word and cannot be told apart here;
        // lint_listing.py --typography is the reliable check on caption text.
        rules.append(Rule(regex: rx(#"[\x{2014}\x{2013}\x{2026}]|\.\.\.|\s-\s"#), level: fail, label: "dash or ellipsis (OCR reads dashes as '-': check the image)"))
    case "--lang": languages.append(value())
    case "--text": printAll = true
    case "-h", "--help": usage()
    default:
        if a.hasPrefix("--") { usage() }
        inputs.append(a)
    }
}
if inputs.isEmpty { usage() }
if languages.isEmpty { languages = ["en-US"] }

// Expand folders into image files.
let exts: Set<String> = ["png", "jpg", "jpeg"]
var files: [String] = []
let fm = FileManager.default
for path in inputs {
    var isDir: ObjCBool = false
    guard fm.fileExists(atPath: path, isDirectory: &isDir) else {
        print("== \(path)\n  cannot read: not found"); exit(2)
    }
    if isDir.boolValue {
        let found = (fm.enumerator(atPath: path)?.allObjects as? [String] ?? [])
            .filter { exts.contains(($0 as NSString).pathExtension.lowercased()) }
            .sorted()
            .map { (path as NSString).appendingPathComponent($0) }
        files += found
    } else {
        files.append(path)
    }
}
if files.isEmpty {
    print("no .png/.jpg/.jpeg images found in \(inputs.joined(separator: ", "))")
    exit(2)
}

func region(_ box: CGRect) -> String {
    // Vision boxes are normalized with the origin at the bottom left.
    if box.maxY >= 1 - band { return "top band" }
    if box.minY <= band { return "bottom band" }
    return "in frame"
}

func stripAllowed(_ s: String) -> String {
    var out = s
    for a in allow {
        out = a.stringByReplacingMatches(in: out, range: NSRange(out.startIndex..., in: out), withTemplate: " ")
    }
    return out
}

var totalFail = 0, totalWarn = 0, unreadable = 0
for path in files {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        print("== \(path)\n  cannot read image"); unreadable += 1; continue
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false   // keep exact words; correction can "fix" a price word away
    request.recognitionLanguages = languages
    do {
        try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
    } catch {
        print("== \(path)\n  OCR failed: \(error.localizedDescription)"); unreadable += 1; continue
    }
    print("== \(path) (\(image.width)x\(image.height))")
    var flagged = 0
    for obs in request.results ?? [] {
        guard let line = obs.topCandidates(1).first?.string else { continue }
        let where_ = region(obs.boundingBox)
        let text = stripAllowed(line)
        var hits: [(String, String, String)] = []
        for rule in rules {
            for m in rule.regex.matches(in: text, range: NSRange(text.startIndex..., in: text)) {
                hits.append((rule.level, (text as NSString).substring(with: m.range), rule.label))
            }
        }
        if printAll && hits.isEmpty { print("  text  \(where_.padding(toLength: 11, withPad: " ", startingAt: 0))  \"\(line)\"") }
        for (level, word, label) in hits {
            print("  \(level)  \(where_.padding(toLength: 11, withPad: " ", startingAt: 0))  \"\(line)\"  -> \"\(word)\": \(label)")
            if level == fail { totalFail += 1 } else { totalWarn += 1 }
            flagged += 1
        }
    }
    if flagged == 0 { print("  clean") }
}
print("\n\(files.count) image(s): \(totalFail) FAIL, \(totalWarn) WARN" + (unreadable > 0 ? ", \(unreadable) unreadable" : ""))
exit(unreadable > 0 ? 2 : (totalFail > 0 ? 1 : 0))
