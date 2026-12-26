import Foundation

/// What the host may say about a change once Apple Mail has been asked for it.
///
/// A change cannot be asked for a second time to find out what the first did:
/// a second archive moves nothing, and a second draft is a second draft. So
/// every failure is one of two kinds, and the answer keeps them apart.
///
/// - **Nothing changed.** The failure proves Mail did not act: the message was
///   not found, or macOS never delivered the Apple Event.
/// - **Unknown.** Mail was sent the event and did not say it succeeded. It
///   may have acted and been slow to answer, or acted in part before it
///   answered with an error.
///
/// Everything here is a decision with no Apple Event in it, so it is tested
/// without Mail (Tests/MailCTLCapabilityHostTests).
enum WriteOutcome {
    /// The code for "Mail was asked, and nobody can say whether it acted".
    static let unknown = "outcome_unknown"

    // The Apple Event Manager's own numbers.
    private static let eventNotPermitted = -1743
    private static let eventWouldRequireUserConsent = -1744
    private static let eventTimedOut = -1712
    private static let processNotFound = -600

    /// What an Apple Event's error says about the event it answers.
    struct EventFailure: Equatable {
        let code: String
        /// False only when macOS never delivered the event to Mail.
        let mayHaveActed: Bool
    }

    /// Read the error of an Apple Event that asked for a change; nil for none.
    ///
    /// Three errors prove the event never reached Mail: macOS refused to send
    /// it (no Automation grant), would have had to ask first, or found no
    /// Mail to send it to. Every other error leaves the outcome open. A
    /// timeout says only that Mail was slow. Any other number is Mail's own
    /// answer, and Mail's scripting does not say how far it got before it
    /// failed: a move can copy the message and then fail to remove it.
    static func eventFailure(_ status: Int) -> EventFailure? {
        switch status {
        case 0:
            return nil
        case eventNotPermitted:
            return EventFailure(code: "automation_denied", mayHaveActed: false)
        case eventWouldRequireUserConsent:
            return EventFailure(code: "automation_undetermined", mayHaveActed: false)
        case processNotFound:
            return EventFailure(code: "mail_not_running", mayHaveActed: false)
        case eventTimedOut:
            return EventFailure(code: "mail_timeout", mayHaveActed: true)
        default:
            return EventFailure(code: "mail_refused", mayHaveActed: true)
        }
    }

    /// The words for a failed Apple Event, as `eventFailure` or
    /// `lookupFailure` read it.
    ///
    /// `draftStarted` is true once Mail has made a draft's outgoing message.
    /// From then on a refusal stops one step, and Mail may already have saved
    /// the draft on its own (see `draftFailure`), so the words say the step
    /// was not carried out, never that nothing was changed.
    static func eventFailureMessage(_ failure: EventFailure, status: Int, draftStarted: Bool = false) -> String {
        switch (failure.code, draftStarted) {
        case ("automation_denied", false):
            return "macOS did not let MailCTL Capability Host send Apple Mail the change, so nothing was changed. " + MailBridge.automationFix
        case ("automation_denied", true):
            return (
                "macOS did not let MailCTL Capability Host send Apple Mail the next step of the draft, so that " +
                "step was not carried out. Allow MailCTL Capability Host to control Mail in System Settings -> " +
                "Privacy & Security -> Automation."
            )
        case ("automation_undetermined", false):
            return (
                "macOS has not yet been asked whether MailCTL Capability Host may control Mail, so " +
                "nothing was changed. Run `mailctl permissions automation` and click OK on the alert."
            )
        case ("automation_undetermined", true):
            return (
                "macOS has not yet been asked whether MailCTL Capability Host may control Mail, so the next " +
                "step of the draft was not carried out. Run `mailctl permissions automation` and click OK on the alert."
            )
        case ("mail_not_running", false):
            return "Apple Mail is not running, so nothing was changed. Open Mail and try again."
        case ("mail_not_running", true):
            return "Apple Mail stopped running before the draft was finished, so the next step was not carried out."
        case ("mail_unavailable", _):
            return (
                "Apple Mail did not answer, so nothing was changed. If Mail is stuck, " +
                "quit and reopen it, then try again."
            )
        case ("mail_timeout", _):
            return (
                "Apple Mail did not answer in time, so MailCTL cannot tell whether " +
                "the change was made. Look in Mail before trying again."
            )
        default:
            return (
                "Apple Mail answered the change with an error (Apple Event error \(status)), so MailCTL " +
                "cannot tell whether any of it was made. Look in Mail before trying again."
            )
        }
    }

    /// Read the error of an Apple Event that looked something up before any
    /// change was asked for; nil when it does not stop the lookup.
    ///
    /// A lookup Mail did not answer reads exactly like a message or a
    /// mailbox that is not there. So a timeout (`mail_unavailable`), a Mail
    /// that has quit, and a refused or unasked Automation grant each stop the
    /// lookup with their own code: nothing has been changed yet. Every other
    /// error is one mailbox answering for itself, and the lookup goes on.
    static func lookupFailure(_ status: Int) -> EventFailure? {
        switch status {
        case eventTimedOut:
            return EventFailure(code: "mail_unavailable", mayHaveActed: false)
        case processNotFound, eventNotPermitted, eventWouldRequireUserConsent:
            return eventFailure(status)
        default:
            return nil
        }
    }

    /// The code an answer carries for a failure, and what caused it.
    ///
    /// A failure that proves nothing changed keeps its code. One that leaves
    /// the outcome open is `outcome_unknown`, with its own code as `cause`.
    /// `mail_timeout` is the exception: it has always meant "unknown", so it
    /// keeps its name, and the client reports it as `outcome_unknown`.
    static func wire(code: String, mayHaveActed: Bool) -> (code: String, cause: String?) {
        guard mayHaveActed, code != "mail_timeout" else { return (code, nil) }
        return (unknown, code)
    }

    /// The fields of one message's row when its change failed.
    ///
    /// `changed` is false when nothing changed and null when nobody knows.
    /// It is never false for a change Mail was sent and did not confirm.
    static func failedRow(code: String, message: String, mayHaveActed: Bool) -> [String: Any] {
        let told = wire(code: code, mayHaveActed: mayHaveActed)
        var row: [String: Any] = [
            "changed": mayHaveActed ? NSNull() : false,
            "code": told.code,
            "message": message,
        ]
        if let cause = told.cause { row["cause"] = cause }
        return row
    }

    /// The fields of a row for a message that was never sent to Mail, because
    /// an earlier one stopped the batch.
    static func notAttemptedRow() -> [String: Any] {
        [
            "changed": false,
            "code": "not_attempted",
            "message": "Not sent to Apple Mail: it stopped answering, or the request ran out of time. Try this message again.",
        ]
    }

    // MARK: - Which clients may ask for a change

    /// Whether the client that sent this `mailEvent` request reads the
    /// host's answer to it correctly.
    ///
    /// A client says so with `outcomes`, the version of the outcome
    /// contract it reads (`MailCTLInfo.outcomesVersion`). An older
    /// build sends no such field, and it must not be answered: it reports a row
    /// with `changed: null` as not changed, and it frees a draft's request
    /// id after `outcome_unknown`, so its retry makes a second draft. Such
    /// a client keeps running after an upgrade, as an MCP server an AI app
    /// started earlier, until that app reconnects. A client from a later
    /// version is taken at its word: it knows this host's answers.
    static func clientReadsOutcomes(_ request: [String: Any]) -> Bool {
        guard let declared = request["outcomes"] as? Int else { return false }
        return declared >= MailCTLInfo.outcomesVersion
    }

    // MARK: - Drafts

    /// What an answer names as the cause when a draft failed after Mail had
    /// made its outgoing message, and Mail then confirmed closing that
    /// message unsaved. It is a cause, never a code: the code is
    /// `outcome_unknown`, because the close proves less than it seems to
    /// (see `draftFailure`).
    static let draftDiscarded = "draft_discarded"

    struct DraftFailure: Equatable {
        let code: String
        let message: String
        /// Always true: see `draftFailure`.
        let mayHaveActed: Bool
    }

    /// Whether a draft whose `save` failed is closed unsaved afterwards.
    ///
    /// Not after a timeout: Mail may have filed the draft before it stopped
    /// answering, and closing it unsaved now could delete it. That draft is
    /// reported as unknown and left alone.
    static func closesAfterFailedSave(_ code: String) -> Bool {
        code != "mail_timeout"
    }

    /// What to answer when a draft failed after its outgoing message existed.
    ///
    /// From the moment Mail makes an outgoing message, Mail autosaves it to
    /// Drafts on its own schedule. So a later failure (a recipient Mail would
    /// not remove, a file it would not attach, a save it refused) does not
    /// prove there is no draft. The host closes the outgoing message without
    /// saving, and `closeStatus` is the Apple Event error of that close.
    ///
    /// Neither answer proves that no draft is left, so both are unknown and
    /// the client keeps the request id either way:
    ///
    /// - 0: Mail confirmed the close. That discards what was not yet saved.
    ///   Apple's `close` says nothing about a copy Mail autosaved before
    ///   it, so one may be in Drafts. A leftover is unlikely, and the
    ///   answer says which case this is: `outcome_unknown` with the cause
    ///   `draft_discarded`.
    /// - anything else: the close was refused, timed out, or never reached
    ///   Mail. The message may still be open and may be saved: unknown, with
    ///   the first failure's own code as the cause.
    static func draftFailure(code: String, message: String, closeStatus: Int) -> DraftFailure {
        if closeStatus == 0 {
            return DraftFailure(
                code: draftDiscarded,
                message: (
                    message + " MailCTL then asked Mail to close the unfinished draft without saving it, and " +
                    "Mail confirmed that. Mail saves an open draft on its own, so a copy it saved before " +
                    "the close may still be in Drafts. Look in Drafts before trying again."
                ),
                mayHaveActed: true
            )
        }
        return DraftFailure(
            code: code,
            message: (
                message + " MailCTL then asked Mail to close the unfinished draft without saving it, and " +
                "Mail did not confirm that (Apple Event error \(closeStatus)), so it may be in Drafts. " +
                "Look in Drafts before trying again."
            ),
            mayHaveActed: true
        )
    }

    // MARK: - A draft Mail has saved

    /// The answer for a saved draft, after Mail was asked to close its
    /// outgoing message. `closeStatus` is the Apple Event error of that
    /// close.
    ///
    /// The draft is saved either way, so `created` stays true and nothing
    /// here is a failure. But a close Mail did not confirm may have left
    /// the message open, and Mail keeps saving an open message, so the
    /// caller is told: a warning, and `partial` in place of `ok`.
    static func afterClosingSavedDraft(_ payload: [String: Any], closeStatus: Int) -> [String: Any] {
        guard closeStatus != 0 else { return payload }
        var told = payload
        let warning = (
            "Mail saved the draft and did not confirm closing it afterwards (Apple Event error \(closeStatus)). " +
            "It may still be open in Mail, which keeps saving an open draft. Look at it in Drafts."
        )
        told["warnings"] = ((payload["warnings"] as? [String]) ?? []) + [warning]
        if (told["status"] as? String) == "ok" { told["status"] = "partial" }
        return told
    }

    /// What looking for a newly saved draft found.
    enum SavedDraft: Equatable {
        /// Mail's number for the new draft, and how many new drafts carry
        /// its subject.
        case found(Int, new: Int)
        /// Not found this time. Worth asking again; the note is for the
        /// caller if it stays this way.
        case pending(String)
        /// The new draft cannot be told from an older one, however often
        /// Mail is asked. The note says why.
        case unverifiable(String)
    }

    /// Pick the draft Mail just saved out of the drafts that carry its
    /// subject.
    ///
    /// The host finds a saved draft by its subject. `earlier` are Mail's
    /// numbers for the drafts that already carried it before the save, and
    /// `now` the numbers after it. Each is nil when Mail did not answer that
    /// listing. The new draft is the one in `now` that is not in `earlier`.
    ///
    /// Without `earlier` there is no telling them apart: an older draft
    /// with the same subject would be reported as the new one, with its own
    /// Message-ID, sender and recipients. A failed listing is not an empty
    /// one, so that case is unverifiable, never a guess.
    static func savedDraft(subject: String, earlier: Set<Int>?, now: Set<Int>?) -> SavedDraft {
        if subject.isEmpty {
            return .unverifiable("Mail saved the draft. A draft with no subject cannot be looked up again, so it was not read back.")
        }
        guard let earlier else {
            return .unverifiable(
                "Mail saved the draft. Before the save, Mail did not say which drafts already had this subject, " +
                "so MailCTL cannot tell the new draft from an older one and did not read it back."
            )
        }
        guard let now else {
            return .pending("Mail saved the draft and did not answer when asked to list Drafts, so it was not read back.")
        }
        let fresh = now.subtracting(earlier)
        guard let newest = fresh.max() else {
            return .pending("Mail accepted the draft, and it has not appeared in Drafts yet.")
        }
        return .found(newest, new: fresh.count)
    }

    /// Read a saved draft until it is complete or `keepLooking` says to stop,
    /// and return the last reading, or nil when there was none.
    static func lastReading<Reading>(
        keepLooking: () -> Bool,
        isComplete: (Reading) -> Bool,
        read: () -> Reading?
    ) -> Reading? {
        var last: Reading?
        repeat {
            guard let reading = read() else { continue }
            last = reading
            if isComplete(reading) { break }
        } while keepLooking()
        return last
    }

    /// One part of a saved draft: what the caller asked it to carry, and
    /// what Mail read back, nil when Mail did not answer for it.
    struct DraftPart {
        /// The part's name in the answer's `draft`, such as "to".
        let key: String
        /// The part's name in a warning, such as "To recipients".
        let what: String
        let asked: [String]
        let found: [String]?
    }

    /// What Mail filed for a saved draft, as the answer's `draft` reports
    /// it, and what is wrong with it. No problems is `verified: true`.
    ///
    /// Mail may add to a draft (an "always Bcc myself" setting, a reply's
    /// own recipients, a forward's attachments), so the check is that
    /// nothing asked for is missing. A part Mail did not answer for is a
    /// problem even when nothing was asked of it, because then nothing
    /// confirms the draft. It is `null` in `filed`, never left out: the
    /// client reads a missing `attachments` as a host that predates them.
    ///
    /// Recipients are compared by address. Attachments are compared by file
    /// name, and counted: a forward can carry two files with one name, and
    /// finding one of them does not account for both.
    static func checkSavedDraft(_ parts: [DraftPart]) -> (filed: [String: Any], problems: [String]) {
        // "Ada <ada@example.com>" goes in; Mail reads back the address alone.
        func bare(_ text: String) -> String {
            if let open = text.lastIndex(of: "<"), let close = text.lastIndex(of: ">"), open < close {
                return String(text[text.index(after: open)..<close]).lowercased()
            }
            return text.trimmingCharacters(in: .whitespaces).lowercased()
        }
        var filed: [String: Any] = [:]
        var problems: [String] = []
        for part in parts {
            guard let found = part.found else {
                filed[part.key] = NSNull()
                problems.append("Mail did not say which \(part.what) the draft has.")
                continue
            }
            filed[part.key] = found
            var gone: [String] = []
            if part.key == "attachments" {
                // Each file asked for takes one file Mail found. Names are
                // compared composed and ignoring case, as the file system
                // compares them.
                func key(_ name: String) -> String { name.precomposedStringWithCanonicalMapping.lowercased() }
                var left = found.map(key)
                for name in part.asked {
                    if let index = left.firstIndex(of: key(name)) { left.remove(at: index) } else { gone.append(name) }
                }
            } else {
                let have = Set(found.map(bare))
                gone = part.asked.filter { !have.contains(bare($0)) }
            }
            if !gone.isEmpty {
                problems.append("The draft is missing \(part.what): \(gone.joined(separator: ", ")).")
            }
        }
        return (filed, problems)
    }

    // MARK: - Accounts by name

    /// Which of Mail's account `names` is `name`, when Mail knows no account
    /// by the id MailCTL lists. Only an answer that cannot be wrong counts:
    /// one account in Mail has the name, and one in MailCTL's list
    /// (`nameIsUnique`), which also holds accounts turned off in Mail. An
    /// account Mail gave no name for ("") could be a second one.
    static func onlyAccount(named name: String, in names: [String], nameIsUnique: Bool) -> Int? {
        let found = names.indices.filter { names[$0] == name }
        return nameIsUnique && found.count == 1 && !names.contains("") ? found[0] : nil
    }

    // MARK: - Mailboxes by name

    /// Which of an account's mailbox `paths` answer to `name`, as indices
    /// into `paths`; empty for none.
    ///
    /// The name comes from the Envelope Index, which keeps Gmail's system
    /// mailboxes under their server path ("[Gmail]/All Mail") where Mail
    /// shows "All Mail", or from a person, who may give only the end of a
    /// nested path ("Receipts" for "2026/Receipts"). So the tiers are: the
    /// path itself; mailboxes whose path ends with the name; then the name
    /// without a server prefix Mail does not show. Each tier is tried as
    /// written and then ignoring case before the next one, so "archive"
    /// finds "Archive" rather than "Projects/archive".
    ///
    /// The prefix is one leading segment: "[Gmail]", "[Google Mail]" or
    /// "INBOX". Dropping any other segment filed "2025/Receipts", which does
    /// not exist, into a top-level "Receipts".
    ///
    /// The first tier that answers is the answer, and it can hold more than
    /// one mailbox: Mail lets two mailboxes in one account share a name, and
    /// the caller is then asked which one they mean.
    ///
    /// When the list was `cutOff`, a better match may be among the mailboxes
    /// that were not read, so only the exact path counts.
    static func mailboxMatches(for name: String, in paths: [String], cutOff: Bool = false) -> [Int] {
        let wanted = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !wanted.isEmpty else { return [] }
        if cutOff { return paths.indices.filter { paths[$0] == wanted } }
        // Each tier gets the path and the name folded the same way.
        let tiers: [(_ path: String, _ name: String) -> Bool] = [
            { path, name in path == name },
            { path, name in path.hasSuffix("/" + name) },
            { path, name in withoutServerPrefix(name).map { path == $0 } ?? false },
        ]
        let folds: [(String) -> String] = [{ $0 }, { $0.lowercased() }]
        for tier in tiers {
            for fold in folds {
                let target = fold(wanted)
                let found = paths.indices.filter { tier(fold(paths[$0]), target) }
                if !found.isEmpty { return found }
            }
        }
        return []
    }

    /// `name` without its first segment when that segment is a server
    /// folder Mail does not show: Gmail's "[Gmail]" (or "[Google Mail]" in
    /// the UK and Germany), or INBOX, in any case. Nil for any other name: a
    /// person's own "[2025]" folder is a folder like any other.
    private static func withoutServerPrefix(_ name: String) -> String? {
        guard let slash = name.firstIndex(of: "/") else { return nil }
        let head = name[..<slash].lowercased()
        let rest = String(name[name.index(after: slash)...])
        guard !rest.isEmpty, ["[gmail]", "[google mail]", "inbox"].contains(head) else { return nil }
        return rest
    }

    /// The path of the mailbox a message is in, from `leaf`, the last
    /// segment that is all Mail gives for it, and `hints`, the paths the
    /// Envelope Index filed the message under. The first hint that ends with
    /// the leaf is the path; without one, the leaf is all there is. A leaf
    /// alone took a message in "2026/Receipts" for one in "Receipts".
    static func sourceMailbox(leaf: String, hints: [String]) -> String {
        guard !leaf.isEmpty else { return "" }
        return hints.first { $0.components(separatedBy: "/").last == leaf } ?? leaf
    }

    // MARK: - Headers

    /// The values of every `name:` header in a raw header block, unfolded.
    ///
    /// Lines may end in CRLF, LF or CR. A header can start its value on the
    /// next line, with nothing after the colon; that value gets no leading
    /// space, so it still compares equal to the Message-ID it names.
    static func headerValues(_ name: String, in headers: String) -> [String] {
        var values: [String] = []
        var current: String?
        let prefix = name.lowercased() + ":"
        let lines = headers
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .components(separatedBy: "\n")
        for line in lines {
            if let first = line.first, first == " " || first == "\t" {
                if let value = current {
                    let more = line.trimmingCharacters(in: .whitespaces)
                    current = value.isEmpty ? more : value + " " + more
                }
                continue
            }
            if let value = current { values.append(value) }
            current = nil
            if line.lowercased().hasPrefix(prefix) {
                current = String(line.dropFirst(prefix.count)).trimmingCharacters(in: .whitespaces)
            }
        }
        if let value = current { values.append(value) }
        return values
    }

    // MARK: - Which message this is

    /// Whether the message Mail answered with is the one the caller asked for.
    ///
    /// `asked` is the Envelope Index's Message-ID, `mails` is what Mail's
    /// scripting calls the message's id. They are two readings of one header
    /// and differ in two ways seen on macOS 26.5.2 (issue #5):
    ///
    /// - A message sent again by a mail gateway or a "redirect" carries a
    ///   `Resent-Message-ID` header. Mail's scripting gives that one; the
    ///   index keeps `Message-ID`.
    /// - For `<<id>>` the index keeps the doubled brackets and Mail drops them.
    ///
    /// So when the two differ, the message's own `Message-ID` header decides.
    /// `headers` reads the header block from Mail, and only then. Anything
    /// but the same id there is another message.
    static func sameMessage(asked: String, mails: String, headers: () -> String?) -> Bool {
        let wanted = bareIdentifier(asked)
        guard !wanted.isEmpty else { return false }
        if bareIdentifier(mails) == wanted { return true }
        guard let own = headers().flatMap({ headerValues("Message-ID", in: $0).first }) else { return false }
        return bareIdentifier(own) == wanted
    }

    /// A Message-ID without the brackets around it, in one case. Mail's
    /// scripting reads a header's UTF-8 as Latin-1, so an id that is UTF-8
    /// read that way is put right first.
    private static func bareIdentifier(_ raw: String) -> String {
        let text = raw.data(using: .isoLatin1).flatMap { String(data: $0, encoding: .utf8) } ?? raw
        let around = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "<>"))
        return text.trimmingCharacters(in: around).lowercased()
    }

    // MARK: - Time

    /// Whether the caller has stopped waiting. Nil is a caller with no
    /// deadline. Past it, the host asks Mail for nothing more it can skip:
    /// while a change is in flight it refuses every other request.
    static func timeIsUp(_ deadline: Date?, now: Date = Date()) -> Bool {
        deadline.map { now >= $0 } ?? false
    }

    // MARK: - A batch

    /// Whether a failure means Mail has stopped answering, or can no longer
    /// be asked, so the rest of a batch is not sent: each would hold the
    /// host for another timeout, or fail the same way.
    static func stopsBatch(_ code: String) -> Bool {
        [
            "mail_timeout", "mail_unavailable", "mail_not_running",
            "automation_denied", "automation_undetermined",
        ].contains(code)
    }

    /// The status and the counts of a change to several messages.
    ///
    /// A message already where the caller wanted it is settled, not failed.
    /// When every message settled but a change Mail took was not confirmed
    /// (`verified` false, or missing because nothing could be checked), the
    /// status is `partial`, as a draft's is when its read-back fails.
    /// `unknown` counts the rows whose `changed` is null, so `changed: 0`
    /// never stands for "nothing changed" on its own.
    static func summary(of rows: [[String: Any]]) -> (status: String, changed: Int, unknown: Int) {
        let changed = rows.filter { ($0["changed"] as? Bool) == true }.count
        let unknown = rows.filter { $0["changed"] is NSNull }.count
        let settled = rows.filter {
            ($0["changed"] as? Bool) == true || ($0["code"] as? String) == "already_there"
        }.count
        let status: String
        if settled == rows.count {
            let unconfirmed = rows.contains {
                ($0["changed"] as? Bool) == true && ($0["verified"] as? Bool) != true
            }
            status = unconfirmed ? "partial" : "ok"
        } else if settled == 0 {
            status = "error"
        } else {
            status = "partial"
        }
        return (status, changed, unknown)
    }
}
