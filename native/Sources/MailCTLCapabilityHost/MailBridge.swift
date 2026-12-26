import AppKit
import Foundation
import MailScripting
import ScriptingBridge

/// Everything MailCTL changes in Apple Mail happens here.
///
/// The Capability Host sends the Apple Events itself, in this process, through
/// ScriptingBridge. It does not run `osascript` and it does not compile
/// AppleScript text. That is not a matter of taste. macOS records an Automation
/// grant against the process that sends the event, so an event sent by another
/// binary would ask the user to trust that binary rather than this signed
/// bundle, and `mailctl osascript` is a refused verb besides.
///
/// Mail performs every change. MailCTL never writes to Mail's own database: the
/// Envelope Index is a local mirror that Mail and maild hold open, a write
/// there would never reach the server, and a bad write costs a full rebuild.
enum MailBridge {
    /// Mail's scripting vocabulary arrives as protocols (see
    /// tools/regenerate_mail_header.py), and ScriptingBridge hands back real
    /// SBObjects that carry them. Naming both halves keeps SBObject's own
    /// methods, such as `lastError`, reachable alongside Mail's terms.
    typealias MailApp = SBApplication & MailApplication
    typealias Account = SBObject & MailAccount
    typealias Mailbox = SBObject & MailMailbox
    typealias Message = SBObject & MailMessage
    typealias Outgoing = SBObject & MailOutgoingMessage

    static let mailBundleIdentifier = "com.apple.mail"

    /// ScriptingBridge's default send timeout is short and a `whose` clause
    /// over a large mailbox is not. In seconds; see `mailApplication(for:)`.
    private static let sendTimeout = 90.0

    /// Four-character codes, spelled out so this file does not depend on how
    /// any one SDK spells the constants.
    private static let bundleIDDescType = DescType(0x62756E64)  // 'bund'
    private static let wildcardDescType = DescType(0x2A2A2A2A)  // '****'

    private static let errEventNotPermitted: OSStatus = -1743
    private static let errEventWouldRequireUserConsent: OSStatus = -1744
    private static let errProcNotFound: OSStatus = -600

    static let automationFix = (
        "Allow MailCTL Capability Host to control Mail in System Settings -> " +
        "Privacy & Security -> Automation. macOS asks once. Until it is allowed, " +
        "every MailCTL change is refused and nothing in Mail is touched."
    )

    struct Failure: Error {
        let code: String
        let message: String
        /// True when Mail was sent a change and did not confirm it, so it may
        /// have been made. See WriteOutcome.
        var mayHaveActed = false
    }

    // MARK: - Permission

    /// What macOS will do when this process sends Apple Mail an Apple Event.
    ///
    /// Nothing is sent to Mail either way: this asks TCC, not Mail. With `ask`
    /// true, macOS shows the Automation alert when it has no answer on record,
    /// which is the only way a background agent can raise that alert on purpose.
    static func automationStatus(ask: Bool) -> (state: String, osStatus: Int) {
        var target = AEAddressDesc()
        var identifier = Array(mailBundleIdentifier.utf8)
        let created = AECreateDesc(bundleIDDescType, &identifier, identifier.count, &target)
        guard created == noErr else { return ("unknown", Int(created)) }
        defer { AEDisposeDesc(&target) }
        let status = AEDeterminePermissionToAutomateTarget(
            &target,
            AEEventClass(wildcardDescType),
            AEEventID(wildcardDescType),
            ask
        )
        switch status {
        case noErr:
            return ("authorized", 0)
        case errEventNotPermitted:
            return ("denied", Int(status))
        case errEventWouldRequireUserConsent:
            return ("undetermined", Int(status))
        case errProcNotFound:
            return ("mailNotRunning", Int(status))
        default:
            return ("unknown", Int(status))
        }
    }

    static func automationPayload(ask: Bool) -> [String: Any] {
        let result = automationStatus(ask: ask)
        var payload: [String: Any] = [
            "status": "ok",
            "protocolVersion": MailCTLInfo.protocolVersion,
            "automation": result.state,
            "osStatus": result.osStatus,
            "target": mailBundleIdentifier,
            "mailRunning": mailIsRunning(),
        ]
        if result.state != "authorized" {
            payload["fix"] = automationFix
        }
        return payload
    }

    // MARK: - Entry point

    static func handle(_ request: [String: Any]) throws -> [String: Any] {
        guard let verb = request["verb"] as? String, !verb.isEmpty else {
            throw Failure(code: "invalid_argument", message: "A mailEvent request needs a verb.")
        }
        switch verb {
        case "draft-create":
            return try createDraft(request)
        case "reply-draft", "forward-draft":
            return try createResponseDraft(verb: verb, request: request)
        case "mailbox-create":
            return try createMailbox(request)
        case "rule-enable", "rule-disable":
            return try setRule(verb: verb, request: request)
        case "mark-read", "mark-unread", "flag", "unflag", "archive", "move":
            return try changeMessages(verb: verb, request: request)
        default:
            throw Failure(
                code: "invalid_argument",
                message: "MailCTL does not send Apple Mail the verb \(verb)."
            )
        }
    }

    // MARK: - Application handle

    /// Every element ScriptingBridge hands back is typed `Any` here, because
    /// this SDK's `SBElementArray` carries no element type.
    private static func elements(_ array: SBElementArray?) -> [Any] {
        guard let array else { return [] }
        let total = array.count
        guard total > 0 else { return [] }
        var items: [Any] = []
        items.reserveCapacity(total)
        var index = 0
        while index < total {
            items.append(array.object(at: index))
            index += 1
        }
        return items
    }

    private static func mailIsRunning() -> Bool {
        !NSRunningApplication.runningApplications(withBundleIdentifier: mailBundleIdentifier).isEmpty
    }

    /// When the client stops waiting for this request.
    private static func deadline(_ request: [String: Any]) -> Date? {
        (request["deadlineEpoch"] as? Double).map { Date(timeIntervalSince1970: $0) }
    }

    private static func mailApplication(for request: [String: Any]) throws -> MailApp {
        guard mailIsRunning() else {
            throw Failure(
                code: "mail_not_running",
                message: (
                    "Apple Mail is not running, so it cannot make this change. " +
                    "Open Mail and run the command again. MailCTL does not open Mail for you."
                )
            )
        }
        let permission = automationStatus(ask: false)
        guard permission.state == "authorized" else {
            throw permissionFailure(permission.state)
        }
        guard let handle: MailApp = SBApplication(bundleIdentifier: mailBundleIdentifier) else {
            throw Failure(
                code: "mail_unavailable",
                message: "Apple Mail did not answer an Apple Event from MailCTL Capability Host."
            )
        }
        boundEvents(handle, by: request)
        MailCTLRecordEventErrors(handle)
        return handle
    }

    /// No event waits longer than the caller does. While a change is in flight
    /// the host refuses every read, so Mail that has stopped answering must
    /// not hold it past the point anyone is listening.
    private static func boundEvents(_ app: MailApp, by request: [String: Any]) {
        let remaining = deadline(request)?.timeIntervalSinceNow ?? sendTimeout
        app.timeout = Int(min(sendTimeout, max(1, remaining)) * 60)  // Ticks, 60 to the second.
    }

    /// A lookup Mail never answered, or could not be sent, reads exactly
    /// like a message that is not there. Tell them apart before saying the
    /// message is gone (WriteOutcome.lookupFailure): nothing has been
    /// changed yet, so this failure can say that too.
    private static func stopIfUnanswered(_ app: MailApp) throws {
        let status = MailCTLTakeEventError(app)
        guard let failed = WriteOutcome.lookupFailure(status) else { return }
        throw Failure(code: failed.code, message: WriteOutcome.eventFailureMessage(failed, status: status))
    }

    private static func permissionFailure(_ state: String) -> Failure {
        switch state {
        case "denied":
            return Failure(
                code: "automation_denied",
                message: "MailCTL Capability Host is not allowed to control Mail. " + automationFix
            )
        case "undetermined":
            return Failure(
                code: "automation_undetermined",
                message: (
                    "macOS has not yet been asked whether MailCTL Capability Host may " +
                    "control Mail. Run `mailctl permissions automation` and click OK on the alert."
                )
            )
        case "mailNotRunning":
            return Failure(
                code: "mail_not_running",
                message: "Apple Mail is not running, so it cannot make this change. Open Mail and try again."
            )
        default:
            return Failure(
                code: "automation_unknown",
                message: "macOS did not say whether MailCTL Capability Host may control Mail. " + automationFix
            )
        }
    }

    /// Send a change to Mail, and throw if Mail refused it.
    ///
    /// ScriptingBridge does not throw. A failed event returns a zero value, and
    /// its error is kept on the object that sent it, never on the application,
    /// so asking the application's `lastError` reported every refused change as
    /// made. `mailApplication(for:)` records every error Mail returns instead (see
    /// `MailCTLRecordEventErrors`), and this clears that record first, so a
    /// lookup that missed a moment earlier is not blamed on the change.
    ///
    /// The code is read through Objective-C. Letting Swift bridge the error
    /// object itself crashed the host: Swift's cast machinery sends the object
    /// `isKindOfClass:`, ScriptingBridge forwards that, and the forwarding
    /// traps. The crash report for it named this exact path.
    ///
    /// What the error proves is WriteOutcome's to say. Only an event macOS
    /// never delivered is a plain failure. A timeout, or an error Mail itself
    /// answered with, is thrown with `mayHaveActed`: Mail may have made the
    /// change, or part of it, and calling that a refusal would invite a
    /// retry, and a second draft.
    ///
    /// `draftStarted` is true for every step after Mail made a draft's
    /// outgoing message, so a refusal there does not say nothing changed.
    private static func change(_ app: MailApp, draftStarted: Bool = false, _ send: () -> Void) throws {
        _ = MailCTLTakeEventError(app)
        send()
        let status = MailCTLTakeEventError(app)
        guard let failed = WriteOutcome.eventFailure(status) else { return }
        throw Failure(
            code: failed.code,
            message: WriteOutcome.eventFailureMessage(failed, status: status, draftStarted: draftStarted),
            mayHaveActed: failed.mayHaveActed
        )
    }

    /// Read something back from Mail, or nil when the read itself failed. A
    /// failed read returns the zero value, and for `unflag` and `mark-unread`
    /// the zero value is the very answer the change hoped for.
    private static func readBack<T>(_ app: MailApp, _ read: () -> T) -> T? {
        _ = MailCTLTakeEventError(app)
        let value = read()
        return MailCTLTakeEventError(app) == 0 ? value : nil
    }

    // MARK: - Mailbox index

    private struct MailboxEntry {
        let path: String
        let box: Mailbox
    }

    /// Where Mail looks up `mailbox "<path>"` for the account MailCTL calls
    /// `name`.
    ///
    /// Mail keeps the On My Mac mailboxes on the application and has no
    /// account by that name: `account "On My Mac"` fails with -1728, and a
    /// mailbox there answers `missing value` for its account (checked against
    /// Mail on 2026-12-03). Asking that account for its mailboxes found none,
    /// so no move into a local mailbox could find its destination.
    private static func mailboxElements(_ app: MailApp, of account: Account?, named name: String) -> SBElementArray? {
        name == onMyMac ? app.mailboxes() : account?.mailboxes()
    }

    /// The mailboxes at the top of the account's tree, where a walk starts.
    private static func mailboxRoots(_ app: MailApp, of account: Account?, named name: String) -> [Any] {
        name == onMyMac ? localRoots(app) : elements(account?.mailboxes())
    }

    /// The On My Mac mailboxes at the top of their tree.
    ///
    /// The application lists every local mailbox, nested ones too, each under
    /// its own name. Walking all of them reached a nested mailbox twice, and
    /// its bare name made a top-level mailbox of the same name impossible to
    /// pick. A nested mailbox's container is another local mailbox; a
    /// top-level one's is an account Mail neither lists nor names (checked
    /// 2026-12-03). One event per mailbox; a container Mail did not name
    /// keeps its mailbox, so a missed answer costs a duplicate, not a mailbox.
    private static func localRoots(_ app: MailApp) -> [Any] {
        let all = elements(app.mailboxes()).compactMap { $0 as? Mailbox }
        let names = Set(all.compactMap(\.name))
        return all.filter { box in
            guard let holder = box.container?.name, !holder.isEmpty else { return true }
            return !names.contains(holder)
        }
    }

    /// One walk of an account's mailbox tree, reused for every message in the
    /// same request. Each step of a walk is an Apple Event and a Gmail account
    /// has a mailbox per label, so walking once per message would cost far more
    /// than the change itself. Finding a message no longer needs the walk (see
    /// `locate(app:row:forms:accountName:hints:)`); finding the mailbox a
    /// message moves into still does.
    ///
    /// It reads `mailboxLimit` mailboxes and one more, which says the list
    /// was cut off (`candidates`).
    private static func mailboxEntries(from roots: [Any]) -> [MailboxEntry] {
        var found: [MailboxEntry] = []
        collect(roots, prefix: "", into: &found, limit: mailboxLimit + 1)
        return found
    }

    private static let mailboxLimit = 400

    private static func collect(
        _ boxes: [Any],
        prefix: String,
        into found: inout [MailboxEntry],
        limit: Int
    ) {
        for item in boxes where found.count < limit {
            guard let box = item as? Mailbox else { continue }
            let name = box.name ?? ""
            let path = prefix.isEmpty ? name : prefix + "/" + name
            found.append(MailboxEntry(path: path, box: box))
            collect(elements(box.mailboxes()), prefix: path, into: &found, limit: limit)
        }
    }

    /// A walk Mail did not answer is not kept: an empty or partial list
    /// would say "no such mailbox" for the rest of the batch. The roots are
    /// read only when the walk is not cached, since reading them is itself
    /// one Apple Event per mailbox.
    private static func mailboxIndex(
        _ app: MailApp,
        from roots: @autoclosure () -> [Any],
        key: String,
        cache: inout [String: [MailboxEntry]]
    ) throws -> [MailboxEntry] {
        if let cached = cache[key] { return cached }
        _ = MailCTLTakeEventError(app)
        let found = mailboxEntries(from: roots())
        try stopIfUnanswered(app)
        cache[key] = found
        return found
    }

    /// Every mailbox that answers to `name`, in Mail's own vocabulary: the
    /// path itself, then a path that ends with it, then the name without a
    /// server prefix such as "[Gmail]/", each as written before ignoring
    /// case. More than one is possible, since Mail lets two mailboxes in one
    /// account share a name. The tiers are WriteOutcome.mailboxMatches.
    private static func candidates(for name: String, in entries: [MailboxEntry]) -> [MailboxEntry] {
        WriteOutcome.mailboxMatches(for: name, in: entries.map(\.path), cutOff: entries.count > mailboxLimit)
            .map { entries[$0] }
    }

    private enum MailboxMatch {
        case found(MailboxEntry)
        case ambiguous([String])
        case missing
    }

    /// One mailbox for `name`, or the reason there is not exactly one. Picking
    /// the first of several would file mail somewhere the caller did not mean.
    private static func match(_ name: String, in entries: [MailboxEntry]) -> MailboxMatch {
        let found = candidates(for: name, in: entries)
        switch found.count {
        case 0: return .missing
        case 1: return .found(found[0])
        default: return .ambiguous(found.map(\.path))
        }
    }

    // MARK: - Finding one message

    private struct Located {
        let message: Message
        /// Mail's own `message id` for it, which can differ from the
        /// Envelope Index's (WriteOutcome.sameMessage).
        let mailsId: String
        let account: Account?
        let accountId: String
        let accountName: String
        let mailboxPath: String

        /// What the mailbox index of this account is kept under. Two accounts
        /// can share a name; On My Mac has no id.
        var accountKey: String { accountId.isEmpty ? accountName : accountId }
    }

    /// Mail reports a message id with angle brackets in some places and without
    /// them in others, and the Envelope Index keeps the header form. Try both
    /// rather than guessing which one this copy of Mail hands back.
    private static func identifierForms(_ raw: String) -> [String] {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return [] }
        if trimmed.hasPrefix("<") && trimmed.hasSuffix(">") && trimmed.count > 2 {
            return [String(trimmed.dropFirst().dropLast()), trimmed]
        }
        return [trimmed, "<" + trimmed + ">"]
    }

    private static func firstMessage(in box: Mailbox, messageId: String) -> Message? {
        guard let messages = box.messages() else { return nil }
        let matches = messages.filtered(using: NSPredicate(format: "messageId == %@", messageId))
        return matches.first as? Message
    }

    /// The account a request names, or nil when Mail has no such account. Two
    /// accounts can share a name (macOS calls every Gmail account Google), so
    /// Mail's own id decides: it is the one MailCTL lists, checked against Mail
    /// on 2026-12-20 for iCloud and IMAP. Should Mail know another kind of
    /// account by another id, the name decides, if only one account has it
    /// (WriteOutcome.onlyAccount).
    private static func findAccount(
        _ app: MailApp, in request: [String: Any], name: String
    ) throws -> (account: Account, id: String)? {
        guard let all = app.accounts() else { return nil }
        let id = request["accountId"] as? String ?? ""
        if !id.isEmpty, let account = MailCTLAccountWithID(all, id),
           readBack(app, { MailCTLAccountID(account) ?? "" }) == id {
            return (account, id)
        }
        let accounts = elements(all).compactMap { $0 as? Account }
        _ = MailCTLTakeEventError(app)
        let names = accounts.map { $0.name ?? "" }
        try stopIfUnanswered(app)
        let unique = request["accountNameUnique"] as? Bool ?? false
        guard let index = WriteOutcome.onlyAccount(named: name, in: names, nameIsUnique: unique) else { return nil }
        return (accounts[index], MailCTLAccountID(accounts[index]) ?? id)
    }

    private static func accountNotFound(_ name: String) -> Failure {
        Failure(
            code: "account_not_found",
            message: (
                "Apple Mail has no account that MailCTL can match to \(name). Check that it is turned on in " +
                "Mail > Settings > Accounts. If two accounts share the name, give each its own name there."
            )
        )
    }

    private static func accounts(app: MailApp, named: String?) -> [Account] {
        let all = elements(app.accounts()).compactMap { $0 as? Account }
        guard let named, !named.isEmpty else { return all }
        let exact = all.filter { ($0.name ?? "") == named }
        if exact.isEmpty { return all }
        // The named account first, the rest after it. MailCTL and Mail can
        // disagree about which account owns a message, and refusing outright
        // would be wrong more often than looking one mailbox further.
        return exact + all.filter { ($0.name ?? "") != named }
    }

    private static func locate(
        app: MailApp,
        target: [String: Any],
        deprioritizing: String?,
        indexes: inout [String: [MailboxEntry]]
    ) throws -> Located {
        let forms = identifierForms((target["messageId"] as? String) ?? "")
        guard !forms.isEmpty else {
            throw Failure(code: "invalid_argument", message: "This message has no Message-ID to look up.")
        }
        var hints = (target["mailboxes"] as? [String]) ?? []
        if let hint = target["mailbox"] as? String { hints.insert(hint, at: 0) }
        let accountName = target["account"] as? String
        if let row = target["rowid"] as? Int, row > 0 {
            return try locate(
                app: app,
                row: row,
                forms: forms,
                target: target,
                accountName: accountName,
                hints: hints
            )
        }
        return try search(
            app: app,
            forms: forms,
            accountName: accountName,
            hints: hints,
            deprioritizing: deprioritizing,
            indexes: &indexes
        )
    }

    /// Find a message by the number Mail itself gives it.
    ///
    /// Mail's `id` for a message is the ROWID the Envelope Index keeps it
    /// under, which is the id every MailCTL listing prints. Measured on
    /// 2026-09-22 against a Gmail and an iCloud account: `message id <n>`
    /// answers in 10 to 60 ms. The `whose` search in `search(...)` took 2.5 to
    /// 3.5 seconds on the same Gmail account, most of it walking the mailbox
    /// tree, and more than a minute for a message that lived only in All Mail.
    ///
    /// Mail resolves that number across its whole library, whatever mailbox
    /// the reference names, provided the mailbox exists: an iCloud message
    /// answered through a Gmail mailbox, and a mailbox Mail does not have
    /// answered nothing. So this names the mailboxes the Envelope Index filed
    /// the message under, then Mail's own inbox, and checks the Message-ID
    /// whichever one answers. A row number can be reused; the Message-ID is
    /// what the caller meant.
    private static func locate(
        app: MailApp,
        row: Int,
        forms: [String],
        target: [String: Any],
        accountName: String?,
        hints: [String]
    ) throws -> Located {
        var account: Account?
        var accountId = target["accountId"] as? String ?? ""
        var containers: [(path: String, messages: SBElementArray?)] = []
        if let accountName, !accountName.isEmpty {
            if accountName != onMyMac {
                if let found = try findAccount(app, in: target, name: accountName) {
                    // Mail's own id from here on, if the name found the account.
                    (account, accountId) = found
                }
            }
            if let boxes = mailboxElements(app, of: account, named: accountName) {
                for hint in hints where !hint.isEmpty {
                    containers.append((hint, MailCTLMailboxNamed(boxes, hint)?.messages()))
                }
            }
        }
        containers.append(("", app.inbox?.messages()))
        for container in containers {
            _ = MailCTLTakeEventError(app)
            guard let messages = container.messages,
                  let message = MailCTLMessageWithID(messages, row),
                  let found = message.messageId, !found.isEmpty
            else {
                try stopIfUnanswered(app)
                continue
            }
            let asked = (target["messageId"] as? String) ?? ""
            let same = WriteOutcome.sameMessage(asked: asked, mails: found) {
                readBack(app) { message.allHeaders ?? "" }
            }
            guard same else {
                try stopIfUnanswered(app)
                throw Failure(
                    code: "message_not_found",
                    message: (
                        "The id \(row) names a different message in Apple Mail now. MailCTL read the Message-ID " +
                        "\(asked), and Mail says \(found). " +
                        "List the mailbox again and use the id it prints."
                    )
                )
            }
            guard container.path.isEmpty else {
                // Mail found the row through the named account's mailbox, and
                // it would have through any account's (A13), so the name is
                // still only the caller's word. Ask Mail whose message it is:
                // acting on the wrong account would file the message into that
                // account's mailboxes, a move between accounts nobody asked for.
                let holder = message.mailbox?.account
                let owner = readBack(app, { MailCTLAccountID(holder) ?? "" }) ?? ""
                if let accountName, !owner.isEmpty, owner != accountId {
                    throw Failure(
                        code: "account_mismatch",
                        message: "The id \(row) is a message in another account (\(holder?.name ?? "unnamed")), not in \(accountName)."
                    )
                }
                return Located(
                    message: message,
                    mailsId: found,
                    account: account,
                    accountId: accountId,
                    accountName: accountName ?? "",
                    mailboxPath: container.path
                )
            }
            // Reached through Mail's inbox, so the mailbox and its account are
            // Mail's to name. The account stays Mail's own reference: two
            // accounts can share a name, and a lookup by name could pick the
            // other one. Mail names a mailbox by its last segment alone, and a
            // leaf took a message in "MailCTL Scratch/Scratch Dup" for one in
            // the top-level "Scratch Dup" (measured 2026-12-03), so the
            // Envelope Index path that ends with it is kept
            // (WriteOutcome.sourceMailbox).
            let box = message.mailbox
            let owner = box?.account
            return Located(
                message: message,
                mailsId: found,
                account: owner,
                accountId: MailCTLAccountID(owner) ?? "",
                accountName: owner?.name ?? accountName ?? "",
                mailboxPath: WriteOutcome.sourceMailbox(leaf: box?.name ?? "", hints: hints)
            )
        }
        throw Failure(
            code: "message_not_found",
            message: (
                "Apple Mail has no message with the id \(row). It may have been moved or " +
                "deleted since MailCTL read it. List the mailbox again and use the id it prints."
            )
        )
    }

    /// Find a message when the caller did not send its row: ask Mail to search
    /// each mailbox for the Message-ID. It costs a walk of the mailbox tree
    /// and a `whose` search per mailbox, seconds on a Gmail account. Every
    /// MailCTL client this host answers sends the row (an older one is
    /// refused before it gets here, see WriteOutcome.clientReadsOutcomes).
    /// This remains for a request that carries none.
    private static func search(
        app: MailApp,
        forms: [String],
        accountName: String?,
        hints: [String],
        deprioritizing: String?,
        indexes: inout [String: [MailboxEntry]]
    ) throws -> Located {
        for account in accounts(app: app, named: accountName) {
            _ = MailCTLTakeEventError(app)
            let name = account.name ?? ""
            let entries = try mailboxIndex(app, from: elements(account.mailboxes()), key: MailCTLAccountID(account) ?? name, cache: &indexes)
            try stopIfUnanswered(app)
            var ordered: [MailboxEntry] = []
            var seen = Set<String>()
            for hint in hints where !hint.isEmpty {
                for entry in candidates(for: hint, in: entries) where seen.insert(entry.path).inserted {
                    ordered.append(entry)
                }
            }
            for entry in entries where seen.insert(entry.path).inserted {
                ordered.append(entry)
            }
            // A Gmail message is filed in All Mail and labelled INBOX, so Mail
            // finds it in both. Archiving it means moving it out of the mailbox
            // it should not stay in, so look in the destination last: finding
            // it there first would read as "already archived" and do nothing.
            if let last = deprioritizing {
                let destination = Set(candidates(for: last, in: entries).map(\.path))
                let tail = ordered.filter { destination.contains($0.path) }
                ordered.removeAll { destination.contains($0.path) }
                ordered.append(contentsOf: tail)
            }
            for entry in ordered {
                for form in forms {
                    if let message = firstMessage(in: entry.box, messageId: form) {
                        return Located(
                            message: message,
                            mailsId: form,
                            account: account,
                            accountId: MailCTLAccountID(account) ?? "",
                            accountName: name,
                            mailboxPath: entry.path
                        )
                    }
                    try stopIfUnanswered(app)
                }
            }
        }
        throw Failure(
            code: "message_not_found",
            message: (
                "Apple Mail could not find that message. It may have been moved or " +
                "deleted since MailCTL read it, or Mail may not have finished syncing."
            )
        )
    }

    // MARK: - Changing messages

    private static func changeMessages(verb: String, request: [String: Any]) throws -> [String: Any] {
        let targets = (request["targets"] as? [[String: Any]]) ?? []
        guard !targets.isEmpty else {
            throw Failure(code: "invalid_argument", message: "`\(verb)` needs at least one message.")
        }
        guard targets.count <= 200 else {
            throw Failure(code: "invalid_argument", message: "`\(verb)` takes at most 200 messages at a time.")
        }
        let app = try mailApplication(for: request)
        var indexes: [String: [MailboxEntry]] = [:]
        var results: [[String: Any]] = []

        // Once Mail stops answering, or the caller has stopped waiting, the
        // rest are not sent: each would hold the host for another timeout.
        let stop = deadline(request)
        var answering = true
        for target in targets {
            let messageId = (target["messageId"] as? String) ?? ""
            var row: [String: Any] = ["messageId": messageId]
            boundEvents(app, by: request)
            guard answering, !WriteOutcome.timeIsUp(stop) else {
                row.merge(WriteOutcome.notAttemptedRow()) { _, new in new }
                results.append(row)
                continue
            }
            do {
                let destination = (target["destination"] as? String)
                    ?? (request["destination"] as? String)
                let located = try locate(
                    app: app,
                    target: target,
                    deprioritizing: (verb == "archive" || verb == "move") ? destination : nil,
                    indexes: &indexes
                )
                row["account"] = located.accountName
                row["foundIn"] = located.mailboxPath
                try apply(
                    verb: verb,
                    to: located,
                    target: target,
                    request: request,
                    app: app,
                    indexes: &indexes,
                    row: &row
                )
            } catch let failure as Failure {
                // A failure in the lookup, or one macOS answered for Mail,
                // changed nothing. One that came back from the change itself
                // leaves this message unknown: `changed` is null, never false.
                row.merge(
                    WriteOutcome.failedRow(
                        code: failure.code,
                        message: failure.message,
                        mayHaveActed: failure.mayHaveActed
                    )
                ) { _, new in new }
                answering = !WriteOutcome.stopsBatch(failure.code)
            }
            results.append(row)
        }

        let summary = WriteOutcome.summary(of: results)
        return [
            "status": summary.status,
            "protocolVersion": MailCTLInfo.protocolVersion,
            "verb": verb,
            "count": results.count,
            "changed": summary.changed,
            "unknown": summary.unknown,
            "results": results,
        ]
    }

    private static func apply(
        verb: String,
        to located: Located,
        target: [String: Any],
        request: [String: Any],
        app: MailApp,
        indexes: inout [String: [MailboxEntry]],
        row: inout [String: Any]
    ) throws {
        let message = located.message
        switch verb {
        case "mark-read", "mark-unread":
            let wanted = verb == "mark-read"
            try change(app) { message.readStatus = wanted }
            let observed = readBack(app) { message.readStatus }
            row["read"] = observed
            row["changed"] = true
            row["verified"] = observed == wanted
        case "flag":
            // Mail's `flag index` is the flag's colour. Setting it over an
            // Apple Event was measured on 2026-09-22 against both a Gmail and
            // an iCloud account: Mail accepts the value and reads it back, and
            // the colour reaches neither the Envelope Index nor the message on
            // disk. So MailCTL sets the flag and leaves the colour to Mail,
            // and reports the index it finds rather than one it claims to set.
            try change(app) { message.flaggedStatus = true }
            let observed = readBack(app) { message.flaggedStatus }
            row["flagged"] = observed
            row["flagIndex"] = readBack(app) { message.flagIndex }
            row["changed"] = true
            row["verified"] = observed == true
        case "unflag":
            try change(app) { message.flaggedStatus = false }
            let observed = readBack(app) { message.flaggedStatus }
            row["flagged"] = observed
            row["changed"] = true
            row["verified"] = observed == false
        case "archive", "move":
            let wanted = (target["destination"] as? String)
                ?? (request["destination"] as? String)
                ?? ""
            guard !wanted.isEmpty else {
                throw Failure(
                    code: "invalid_argument",
                    message: "`\(verb)` needs the name of the mailbox to move the message into."
                )
            }
            guard located.account != nil || located.accountName == onMyMac else {
                throw Failure(
                    code: "mailbox_not_found",
                    message: "Apple Mail did not say which account holds this message, so MailCTL cannot find \(wanted)."
                )
            }
            let entries = try mailboxIndex(
                app,
                from: mailboxRoots(app, of: located.account, named: located.accountName),
                key: located.accountKey,
                cache: &indexes
            )
            let destination: MailboxEntry
            switch match(wanted, in: entries) {
            case .found(let entry):
                destination = entry
            case .ambiguous(let paths):
                throw Failure(
                    code: "mailbox_ambiguous",
                    message: (
                        "More than one mailbox in the account \(located.accountName) answers to " +
                        "\(wanted): \(paths.joined(separator: ", ")). Give the full path of the one you mean."
                    )
                )
            case .missing where entries.count > mailboxLimit:
                throw Failure(
                    code: "mailbox_not_found",
                    message: (
                        "The account \(located.accountName) has more than \(mailboxLimit) mailboxes. MailCTL reads the first " +
                        "\(mailboxLimit), and none of them is exactly \(wanted), so it moved nothing. Give the mailbox's " +
                        "full path, or move the message in Mail."
                    )
                )
            case .missing:
                throw Failure(
                    code: "mailbox_not_found",
                    message: "Apple Mail has no mailbox called \(wanted) in the account \(located.accountName)."
                )
            }
            var source: MailboxEntry?
            if case .found(let entry) = match(located.mailboxPath, in: entries) {
                source = entry
            }
            if let source, source.path == destination.path {
                row["changed"] = false
                row["verified"] = true
                row["destination"] = destination.path
                row["code"] = "already_there"
                row["message"] = "That message is already in \(destination.path)."
                return
            }
            // Mail's `message` class does not respond to the Standard Suite
            // `move` command: its dictionary lists only open, bounce, forward,
            // redirect and reply. Filing a message somewhere else is a change
            // to its `mailbox` property, which the dictionary does declare as
            // writable, and which is what every AppleScript for this says.
            try change(app) { message.mailbox = destination.box }
            row["destination"] = destination.path
            row["changed"] = true
            // Prove it by looking where the message used to be, not where it
            // went. Both answer the question, and only one of them is cheap: an
            // archive lands in a mailbox that can hold every message an account
            // has ever had, and asking Mail to find one message in All Mail took
            // over a minute when this was first written. Asking by row number
            // does not answer it either: Mail finds a row wherever it is filed.
            if let source {
                // Mail searches its own `message id`, so ask for that one: a
                // search for an id Mail does not use finds nothing. So does a
                // search Mail failed to answer. Either would read as proof
                // that the message left.
                let stillThere = readBack(app) {
                    firstMessage(in: source.box, messageId: located.mailsId) != nil
                }
                let left = stillThere == false
                row["verified"] = left
                if left { row["leftMailbox"] = source.path }
            }
            // Nothing is read back here on purpose. The message now has a new
            // row, so its old number no longer names it, and looking it up in
            // the mailbox it landed in means asking Mail to scan that mailbox.
            // The client checks the Envelope Index instead, which answers in
            // milliseconds and is what every MailCTL read already reports.
        default:
            throw Failure(code: "invalid_argument", message: "MailCTL does not send Apple Mail the verb \(verb).")
        }
    }

    // MARK: - Drafts

    private static func stringList(_ value: Any?) -> [String] {
        guard let items = value as? [Any] else { return [] }
        return items.compactMap { $0 as? String }.filter { !$0.isEmpty }
    }

    private static func senderLine(app: MailApp, draft: [String: Any], accountName: String) throws -> String {
        guard let (account, _) = try findAccount(app, in: draft, name: accountName) else {
            throw accountNotFound(accountName)
        }
        guard let address = (account.emailAddresses ?? []).first, !address.isEmpty else {
            throw Failure(code: "account_not_found", message: "Apple Mail gives no address for the account \(accountName).")
        }
        let full = account.fullName ?? ""
        return full.isEmpty ? address : full + " <" + address + ">"
    }

    /// Mail's numbers for the drafts that carry `subject`, in one Apple Event,
    /// or nil when Mail did not answer. A failed listing comes back from
    /// ScriptingBridge as an empty one, so the event's error is read: "no
    /// such drafts" and "Mail did not say" must not look alike
    /// (WriteOutcome.savedDraft). No subject is no question, and no event.
    private static func draftNumbers(_ app: MailApp, subject: String) -> Set<Int>? {
        guard !subject.isEmpty else { return [] }
        guard let messages = app.draftsMailbox?.messages() else { return nil }
        let predicate = NSPredicate(format: "subject == %@", subject)
        return readBack(app) { Set(MailCTLMessageIDsMatching(messages, predicate).map { $0.intValue }) }
    }

    /// Where the client leaves the files a draft attaches (mailctl/drafts.py).
    static func stagingDirectory() -> URL {
        Paths.supportDirectory().appendingPathComponent("staging", isDirectory: true)
    }

    /// The files a draft asks for, checked before anything is made in Mail.
    ///
    /// The client copies every file into MailCTL's staging directory first,
    /// and this accepts nothing else. Mail reads an attachment through the file
    /// URL this host sends it, and this host holds Full Disk Access, so a path
    /// from anywhere would let any caller of the socket attach a file that only
    /// the host can read. A staged file is one the client already read with its
    /// own permissions.
    ///
    /// This is a first filter only. Mail is never given these paths: it gets
    /// copies the host makes in Mail's own container (`withMailCopies`).
    private static func attachmentURLs(_ value: Any?) throws -> [URL] {
        let paths = stringList(value)
        guard paths.count <= 20 else {
            throw Failure(code: "invalid_argument", message: "A draft takes at most 20 attachments.")
        }
        let root = stagingDirectory().resolvingSymlinksInPath().standardizedFileURL.path + "/"
        return try paths.map { path in
            let url = URL(fileURLWithPath: path).resolvingSymlinksInPath().standardizedFileURL
            var info = stat()
            guard path.hasPrefix("/"), url.path.hasPrefix(root),
                  lstat(path, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG else {
                throw Failure(
                    code: "attachment_refused",
                    message: "MailCTL attaches only files it staged itself, and \(url.lastPathComponent) is not one."
                )
            }
            // The path as sent, not as resolved: the copy refuses any link in it.
            return URL(fileURLWithPath: path)
        }
    }

    /// Run `body` with copies of the staged files in Mail's own container
    /// (AttachmentCopies), which no other process can change before Mail
    /// reads them. They are made before Mail is asked anything, so a refusal
    /// here changes nothing. They go once the outcome is known. After a
    /// failure that may have left a draft, Mail may still read them, so they
    /// stay until the next draft finds them an hour old, or the host restarts.
    private static func withMailCopies<T>(of staged: [URL], _ body: ([URL]) throws -> T) throws -> T {
        // Writing into Mail's container takes a grant for it: Choose Folders
        // or Full Disk Access. Without one the copy would fail, or make macOS
        // ask about another app's data.
        if !staged.isEmpty, FullDiskAccess.folders()["mailContainer"] != "authorized" {
            throw Failure(
                code: "attachment_refused",
                message: "MailCTL Capability Host needs access to ~/Library/Containers/com.apple.mail to hand " +
                    "Mail a draft's attachments. Add that folder to its Choose Folders grant in System Settings " +
                    "→ Privacy & Security → Files & Folders, or turn on Full Disk Access for it. " +
                    "Then `mailctl permissions restart-host`."
            )
        }
        let copies: AttachmentCopies
        do {
            copies = try AttachmentCopies.make(staged, stagingRoot: stagingDirectory())
        } catch let refusal as AttachmentCopies.Refusal {
            throw Failure(code: "attachment_refused", message: refusal.message)
        }
        do {
            let result = try body(copies.files)
            copies.remove()
            return result
        } catch let failure as Failure where failure.mayHaveActed {
            throw failure
        } catch {
            copies.remove()
            throw error
        }
    }

    /// What the caller asked the draft to carry, so the read-back can check it.
    private struct Wanted {
        var to: [String] = []
        var cc: [String] = []
        var bcc: [String] = []
        var attachments: [String] = []
    }

    private static func wanted(_ draft: [String: Any], files: [URL]) -> Wanted {
        Wanted(
            to: stringList(draft["to"]),
            cc: stringList(draft["cc"]),
            bcc: stringList(draft["bcc"]),
            attachments: files.map(\.lastPathComponent)
        )
    }

    /// Close an outgoing message without saving it, after `failure` stopped
    /// its draft, and return the failure to report.
    ///
    /// Mail autosaves an open outgoing message, so the failure alone does not
    /// prove there is no draft, and neither does this close: it discards
    /// what Mail had not saved yet, not a copy it already saved. So the
    /// failure always comes back as one that may have left a draft. The
    /// close's own error is read, never forgotten, and decides what the
    /// answer names as the cause (WriteOutcome.draftFailure).
    private static func abandon(_ app: MailApp, _ message: Outgoing, after failure: Failure) -> Failure {
        _ = MailCTLTakeEventError(app)
        MailCTLCloseOutgoing(message, false)
        let closed = MailCTLTakeEventError(app)
        let told = WriteOutcome.draftFailure(code: failure.code, message: failure.message, closeStatus: closed)
        return Failure(code: told.code, message: told.message, mayHaveActed: told.mayHaveActed)
    }

    /// Run steps on an outgoing message Mail has made and not yet saved.
    ///
    /// Every step between making the message and saving it goes through
    /// here, so no failure can leave the message open in Mail without the
    /// caller being told: a failed step closes it unsaved (`abandon`), and
    /// the caller is told the draft may exist.
    private static func unsaved<T>(_ app: MailApp, _ message: Outgoing, _ steps: () throws -> T) throws -> T {
        do {
            return try steps()
        } catch let failure as Failure {
            throw abandon(app, message, after: failure)
        }
    }

    /// Fill a new outgoing message and save it to Drafts.
    ///
    /// A failure before `save` closes the message unsaved rather than leave a
    /// half-made message that Mail would autosave later. So does a `save`
    /// Mail answered with an error. A timeout in `save` is thrown as it is:
    /// Mail may have filed the draft before it stopped answering, and closing
    /// it unsaved now could delete it.
    ///
    /// Every step is bounded again by what is left of the caller's time.
    private static func fillAndSave(
        _ app: MailApp,
        _ message: Outgoing,
        wanted: Wanted,
        files: [URL],
        content: String?,
        request: [String: Any]
    ) throws {
        try unsaved(app, message) {
            if let content, !content.isEmpty {
                boundEvents(app, by: request)
                try change(app, draftStarted: true) { MailCTLSetContent(message, content) }
            }
            boundEvents(app, by: request)
            try change(app, draftStarted: true) {
                add(addresses: wanted.to, as: "to recipient", app: app, to: message.toRecipients())
                add(addresses: wanted.cc, as: "cc recipient", app: app, to: message.ccRecipients())
                add(addresses: wanted.bcc, as: "bcc recipient", app: app, to: message.bccRecipients())
            }
            try AttachmentCopies.attach(
                files,
                one: { file in
                    boundEvents(app, by: request)
                    try change(app, draftStarted: true) { MailCTLAttachFile(app, message, file) }
                },
                listed: { readBack(app) { MailCTLAttachmentCount(message) } }
            )
        }
        do {
            boundEvents(app, by: request)
            try change(app, draftStarted: true) { MailCTLSaveScriptingObject(message) }
        } catch let failure as Failure where WriteOutcome.closesAfterFailedSave(failure.code) {
            throw abandon(app, message, after: failure)
        }
    }

    /// Make a draft and leave it in Drafts. Nothing here can send: `send` is a
    /// refused verb in MailCTL, and this never calls Mail's send command.
    private static func createDraft(_ request: [String: Any]) throws -> [String: Any] {
        let draft = (request["draft"] as? [String: Any]) ?? [:]
        let subject = (draft["subject"] as? String) ?? ""
        let body = (draft["body"] as? String) ?? ""
        let staged = try attachmentURLs(draft["attachments"])
        return try withMailCopies(of: staged) { files in
            try createDraft(request, draft: draft, subject: subject, body: body, files: files)
        }
    }

    private static func createDraft(
        _ request: [String: Any],
        draft: [String: Any],
        subject: String,
        body: String,
        files: [URL]
    ) throws -> [String: Any] {
        let app = try mailApplication(for: request)

        var sender = draft["sender"] as? String
        if sender == nil, let accountName = draft["account"] as? String, !accountName.isEmpty {
            sender = try senderLine(app: app, draft: draft, accountName: accountName)
        }

        // The drafts that already carry this subject, so the new one can be
        // told apart from them afterwards. Reading back by subject alone
        // reported an older draft as the one just saved, with its Message-ID
        // and its sender, whenever the subject had been used before. Nil
        // when Mail did not answer: the draft is then saved and not read back.
        boundEvents(app, by: request)
        let earlier = draftNumbers(app, subject: subject)

        var properties: [String: Any] = [
            "subject": subject,
            "content": body,
            "visible": false,
        ]
        if let sender { properties["sender"] = sender }

        guard let message = MailCTLMakeOutgoingMessage(app, properties) else {
            throw Failure(code: "draft_failed", message: "Apple Mail does not know how to make an outgoing message.")
        }
        // This event makes the outgoing message. If it fails, there is no
        // message this host can name to close, so what the failure proves is
        // `change`'s to say: nothing when macOS never delivered the event,
        // unknown when Mail timed out or answered with an error.
        boundEvents(app, by: request)
        try change(app) { app.outgoingMessages()?.add(message) }
        let asked = wanted(draft, files: files)
        try fillAndSave(app, message, wanted: asked, files: files, content: nil, request: request)

        let payload: [String: Any] = [
            "verb": "draft-create",
            "subject": subject,
            "to": asked.to,
            "cc": asked.cc,
            "bcc": asked.bcc,
            "sender": sender ?? "",
        ]
        return finish(app, message, subject: subject, earlier: earlier, wanted: asked, payload: payload, request: request)
    }

    /// A reply or a forward, made by Mail from the message the caller named.
    ///
    /// Mail's own `reply` and `forward` commands write the subject, the
    /// recipients of a reply (Reply-To before From), and the In-Reply-To and
    /// References headers that thread the answer. They write no text: without a
    /// window, Mail leaves the body empty. So the client sends the whole text,
    /// quote included, and this sets it. Setting it drops the attachments Mail
    /// carried into a forward, so the client stages the original's attachments
    /// and they arrive here with the caller's own.
    ///
    /// Measured on 2026-09-26 (macOS 27.0): replying to a message in Drafts left
    /// Mail's scripting waiting on itself until Mail was quit. The client
    /// refuses a draft as the source before it gets here.
    private static func createResponseDraft(verb: String, request: [String: Any]) throws -> [String: Any] {
        let targets = (request["targets"] as? [[String: Any]]) ?? []
        guard targets.count == 1 else {
            throw Failure(code: "invalid_argument", message: "`\(verb)` answers exactly one message.")
        }
        let draft = (request["draft"] as? [String: Any]) ?? [:]
        let staged = try attachmentURLs(draft["attachments"])
        return try withMailCopies(of: staged) { files in
            try createResponseDraft(verb: verb, request: request, target: targets[0], draft: draft, files: files)
        }
    }

    private static func createResponseDraft(
        verb: String,
        request: [String: Any],
        target: [String: Any],
        draft: [String: Any],
        files: [URL]
    ) throws -> [String: Any] {
        let targets = [target]
        let app = try mailApplication(for: request)
        var indexes: [String: [MailboxEntry]] = [:]
        let located = try locate(app: app, target: targets[0], deprioritizing: nil, indexes: &indexes)
        let source = located.message

        var made: Outgoing?
        boundEvents(app, by: request)
        if verb == "reply-draft" {
            let all = (draft["replyAll"] as? Bool) ?? false
            try change(app) { made = MailCTLReply(source, all) }
        } else {
            try change(app) { made = MailCTLForward(source) }
        }
        guard let message = made else {
            // Mail answered without an error and without a message. It was
            // asked to make one, and this host has nothing to close.
            throw Failure(
                code: "draft_failed",
                message: (
                    "Apple Mail did not hand back the \(verb == "reply-draft" ? "reply" : "forward") it was asked to make, " +
                    "so MailCTL cannot tell whether one exists. Look in Drafts before trying again."
                ),
                mayHaveActed: true
            )
        }
        // Mail wrote the subject, "Re: ..." or "Fwd: ...". It is how the saved
        // draft is found again, so it is read before anything is saved.
        boundEvents(app, by: request)
        let subject = readBack(app) { message.subject ?? "" } ?? ""
        let earlier = draftNumbers(app, subject: subject)
        // The outgoing message exists from here on, so this failure is
        // cleaned up after like any other before the save.
        var excluded: [String] = []
        if verb == "reply-draft", (draft["replyAll"] as? Bool) == true {
            boundEvents(app, by: request)
            excluded = try unsaved(app, message) {
                try dropOwnAddresses(app, message, also: stringList(draft["exclude"]))
            }
        }
        let asked = wanted(draft, files: files)
        try fillAndSave(
            app, message, wanted: asked, files: files, content: draft["content"] as? String, request: request
        )

        let sourceId = (targets[0]["messageId"] as? String) ?? ""
        var payload: [String: Any] = [
            "verb": verb,
            "subject": subject,
            "to": asked.to,
            "cc": asked.cc,
            "bcc": asked.bcc,
            "sender": "",
            "source": [
                "messageId": sourceId,
                "account": located.accountName,
                "foundIn": located.mailboxPath,
            ],
        ]
        if !excluded.isEmpty { payload["excluded"] = excluded }
        return finish(
            app,
            message,
            subject: subject,
            earlier: earlier,
            wanted: asked,
            payload: payload,
            inReplyTo: verb == "reply-draft" ? sourceId : nil,
            request: request
        )
    }

    /// Take the caller's own addresses out of a reply to all.
    ///
    /// Mail leaves out only the addresses it has on record for its accounts,
    /// and a message can arrive at an alias Mail does not list: measured on
    /// 2026-09-26, a reply to all kept the iCloud alias the original was sent
    /// to in Cc. So the client adds the addresses it knows are the caller's
    /// (its own account list, and the address the original was delivered to),
    /// Mail's own list is added here, and every match is removed, unless that
    /// would leave the reply with nobody to go to.
    private static func dropOwnAddresses(_ app: MailApp, _ message: Outgoing, also: [String]) throws -> [String] {
        var own = Set(also.map { $0.lowercased() })
        for account in elements(app.accounts()).compactMap({ $0 as? Account }) {
            for address in readBack(app, { account.emailAddresses ?? [] }) ?? [] {
                own.insert(address.lowercased())
            }
        }
        let to = readBack(app) { MailCTLAddresses(message.toRecipients()) } ?? []
        let cc = readBack(app) { MailCTLAddresses(message.ccRecipients()) } ?? []
        let everyone = to + cc
        guard everyone.contains(where: { !own.contains($0.lowercased()) }) else { return [] }
        var removed: [String] = []
        try change(app, draftStarted: true) {
            removed += MailCTLRemoveRecipients(message.toRecipients(), own)
            removed += MailCTLRemoveRecipients(message.ccRecipients(), own)
        }
        return removed
    }

    /// How long a saved draft gets to hold everything asked for.
    private static let settleTime: TimeInterval = 30

    /// One look at a saved draft: how many new drafts carry the subject, what
    /// the newest holds, and what is wrong with it (WriteOutcome.checkSavedDraft).
    private struct DraftReading {
        let saved: MailMessage
        let fresh: Int
        let filed: [String: Any]
        let problems: [String]
    }

    /// Find the draft the outgoing message became, read it back until it is
    /// complete, and close the message.
    ///
    /// Everything here runs after Mail saved the draft, so nothing here throws:
    /// a draft exists, and the caller has to be told so even when MailCTL
    /// cannot prove what is in it. `status` is `partial` then, `created` stays
    /// true, and the words say to look in Drafts before trying again.
    private static func finish(
        _ app: MailApp,
        _ message: Outgoing,
        subject: String,
        earlier: Set<Int>?,
        wanted: Wanted,
        payload base: [String: Any],
        inReplyTo: String? = nil,
        request: [String: Any]
    ) -> [String: Any] {
        let payload = readBackSaved(
            app, message, subject: subject, earlier: earlier, wanted: wanted, payload: base, inReplyTo: inReplyTo,
            request: request
        )
        // Mail keeps an outgoing message open until it is closed, and keeps
        // autosaving it. A draft that was read back stays as it was read: the
        // message is closed without another save, which would file it again
        // under a new number and Message-ID. The close's own error is read: a
        // close Mail did not confirm is reported beside what the read-back found.
        boundEvents(app, by: request)
        _ = MailCTLTakeEventError(app)
        MailCTLCloseOutgoing(message, payload["draft"] == nil)
        let closed = MailCTLTakeEventError(app)
        return WriteOutcome.afterClosingSavedDraft(payload, closeStatus: closed)
    }

    /// Find the draft Mail just saved and say what is in it.
    ///
    /// Mail answers an attach, and a new recipient, before it has finished
    /// putting it in the message, and `save` files what is there by then. So
    /// the message stays open, and is saved again every second, until the
    /// draft holds everything asked for, for at most `settleTime`. The last
    /// reading is the one reported.
    ///
    /// Each round of looking is bounded by what is left of the caller's
    /// time, and once that has run out the draft is reported saved and not
    /// read back: the host answers nothing else while this runs.
    private static func readBackSaved(
        _ app: MailApp,
        _ message: Outgoing,
        subject: String,
        earlier: Set<Int>?,
        wanted: Wanted,
        payload base: [String: Any],
        inReplyTo: String?,
        request: [String: Any]
    ) -> [String: Any] {
        var payload = base
        payload["status"] = "ok"
        payload["protocolVersion"] = MailCTLInfo.protocolVersion
        payload["created"] = true
        let drafts = app.draftsMailbox
        payload["mailbox"] = drafts?.name ?? "Drafts"

        func unverified(_ note: String) -> [String: Any] {
            payload["status"] = "partial"
            payload["verified"] = false
            payload["note"] = note + " Look in Drafts before trying again."
            return payload
        }
        // Which draft is the new one is WriteOutcome.savedDraft's to say.
        // Asked first with nothing listed: no subject, or no list from
        // before the save, is settled without another Apple Event.
        var looked = WriteOutcome.savedDraft(subject: subject, earlier: earlier, now: [])
        if case .unverifiable(let note) = looked {
            return unverified(note)
        }
        let settled = Date().addingTimeInterval(settleTime)
        var nextSave = Date().addingTimeInterval(1)
        let reading: DraftReading? = WriteOutcome.lastReading(
            keepLooking: {
                guard Date() < settled, !WriteOutcome.timeIsUp(deadline(request)) else { return false }
                Thread.sleep(forTimeInterval: 0.3)
                if Date() >= nextSave {
                    boundEvents(app, by: request)
                    MailCTLSaveScriptingObject(message)
                    nextSave = Date().addingTimeInterval(1)
                }
                return true
            },
            isComplete: { $0.fresh == 1 && $0.problems.isEmpty },
            read: {
                guard !WriteOutcome.timeIsUp(deadline(request)) else {
                    looked = .pending("Mail saved the draft, and the request ran out of time before MailCTL could read it back.")
                    return nil
                }
                boundEvents(app, by: request)
                looked = WriteOutcome.savedDraft(subject: subject, earlier: earlier, now: draftNumbers(app, subject: subject))
                guard case .found(let number, let fresh) = looked, let messages = drafts?.messages(),
                      let saved = MailCTLMessageWithID(messages, number) else { return nil }
                boundEvents(app, by: request)
                // What Mail filed, next to what was asked for.
                let check = WriteOutcome.checkSavedDraft([
                    .init(key: "to", what: "To recipients", asked: wanted.to,
                          found: readBack(app) { MailCTLAddresses(saved.toRecipients()) }),
                    .init(key: "cc", what: "Cc recipients", asked: wanted.cc,
                          found: readBack(app) { MailCTLAddresses(saved.ccRecipients()) }),
                    .init(key: "bcc", what: "Bcc recipients", asked: wanted.bcc,
                          found: readBack(app) { MailCTLAddresses(saved.bccRecipients()) }),
                    .init(key: "attachments", what: "attachments", asked: wanted.attachments,
                          found: readBack(app) { MailCTLNames(saved.mailAttachments()) }),
                ])
                return DraftReading(saved: saved, fresh: fresh, filed: check.filed, problems: check.problems)
            }
        )
        guard let reading else {
            if case .pending(let note) = looked { return unverified(note) }
            return unverified("Mail accepted the draft, and it has not appeared in Drafts yet.")
        }
        let (saved, fresh, problems) = (reading.saved, reading.fresh, reading.problems)
        // When the caller named no account, Mail chose one while saving.
        // Report the address the draft actually carries.
        if (payload["sender"] as? String)?.isEmpty ?? true,
           let chosen = readBack(app, { saved.sender ?? "" }), !chosen.isEmpty {
            payload["sender"] = chosen
        }
        var filed = reading.filed
        if let inReplyTo {
            let headers = readBack(app) { saved.allHeaders ?? "" } ?? ""
            let threaded = WriteOutcome.headerValues("In-Reply-To", in: headers).contains { value in
                identifierForms(inReplyTo).contains { $0.caseInsensitiveCompare(value) == .orderedSame }
            }
            filed["inReplyTo"] = WriteOutcome.headerValues("In-Reply-To", in: headers).first ?? NSNull()
            payload["threaded"] = threaded
        }
        payload["draft"] = filed
        if fresh > 1 {
            payload["note"] = (
                "Mail filed \(fresh) new drafts with this subject while this ran. " +
                "This reports the newest."
            )
        }
        payload["verified"] = problems.isEmpty
        if !problems.isEmpty {
            payload["status"] = "partial"
            payload["warnings"] = problems
        }
        return payload
    }

    private static func add(
        addresses: [String],
        as className: String,
        app: MailApp,
        to list: SBElementArray?
    ) {
        guard let list else { return }
        for address in addresses {
            guard let recipient = MailCTLMakeRecipient(app, className, address) else { continue }
            list.add(recipient)
        }
    }

    // MARK: - Mailboxes and rules

    /// The name MailCTL's `accounts` gives the mailboxes that belong to no
    /// account. Mail's scripting interface keeps them on the application.
    private static let onMyMac = "On My Mac"

    /// Make one mailbox, and say whether Mail then lists it.
    ///
    /// The target is an account and a path. A path that already exists is
    /// reported and left alone, as a second archive of an archived message is.
    private static func createMailbox(_ request: [String: Any]) throws -> [String: Any] {
        let spec = (request["mailbox"] as? [String: Any]) ?? [:]
        let name = ((spec["name"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let accountName = (spec["account"] as? String) ?? ""
        guard !name.isEmpty, !accountName.isEmpty else {
            throw Failure(code: "invalid_argument", message: "`mailbox-create` needs an account and a mailbox name.")
        }
        let app = try mailApplication(for: request)

        var container: SBElementArray?
        if accountName == onMyMac {
            container = app.mailboxes()
        } else {
            guard let (account, _) = try findAccount(app, in: spec, name: accountName) else {
                throw accountNotFound(accountName)
            }
            container = account.mailboxes()
        }
        func paths() -> [String] {
            var found: [MailboxEntry] = []
            collect(accountName == onMyMac ? localRoots(app) : elements(container), prefix: "", into: &found, limit: 2000)
            return found.map(\.path)
        }
        var payload: [String: Any] = [
            "status": "ok",
            "protocolVersion": MailCTLInfo.protocolVersion,
            "verb": "mailbox-create",
            "account": accountName,
            "mailbox": name,
        ]
        if let existing = paths().first(where: { $0.caseInsensitiveCompare(name) == .orderedSame }) {
            payload["mailbox"] = existing
            payload["changed"] = false
            payload["verified"] = true
            payload["existedBefore"] = true
            payload["code"] = "already_there"
            payload["message"] = "\(accountName) already has a mailbox called \(existing)."
            return payload
        }
        guard let box = MailCTLMakeMailbox(app, name) else {
            throw Failure(code: "mailbox_failed", message: "Apple Mail does not know how to make a mailbox.")
        }
        boundEvents(app, by: request)
        try change(app) { container?.add(box) }
        payload["changed"] = true
        payload["existedBefore"] = false
        // A new IMAP mailbox is created on the server first, so give Mail a
        // moment before deciding it is not there. Each round is bounded by
        // the caller's time, and none starts once that has run out.
        var exists = false
        var outOfTime = false
        for attempt in 0..<6 {
            outOfTime = WriteOutcome.timeIsUp(deadline(request))
            if outOfTime { break }
            boundEvents(app, by: request)
            exists = paths().contains { $0.caseInsensitiveCompare(name) == .orderedSame }
            if exists || attempt == 5 { break }
            Thread.sleep(forTimeInterval: 0.5)
        }
        payload["verified"] = exists
        if !exists {
            payload["status"] = "partial"
            payload["note"] = outOfTime
                ? "Mail accepted the new mailbox, and the request ran out of time before MailCTL could see it listed. Look in Mail before trying again."
                : "Mail accepted the new mailbox and does not list it yet. Look in Mail before trying again."
        }
        return payload
    }

    /// Turn one rule on or off, by its exact name, and read the answer back.
    private static func setRule(verb: String, request: [String: Any]) throws -> [String: Any] {
        let spec = (request["rule"] as? [String: Any]) ?? [:]
        let name = (spec["name"] as? String) ?? ""
        guard !name.isEmpty else {
            throw Failure(code: "invalid_argument", message: "`\(verb)` needs the name of a rule.")
        }
        let wanted = verb == "rule-enable"
        let app = try mailApplication(for: request)
        guard let rules = app.rules() else {
            throw Failure(code: "rule_not_found", message: "Apple Mail did not list its rules.")
        }
        let names = readBack(app) { MailCTLNames(rules) } ?? []
        let matches = names.indices.filter { names[$0] == name }
        guard !matches.isEmpty else {
            throw Failure(code: "rule_not_found", message: "Apple Mail has no rule called \(name).")
        }
        guard matches.count == 1 else {
            throw Failure(
                code: "rule_ambiguous",
                message: "Apple Mail has \(matches.count) rules called \(name). Rename one in Mail first."
            )
        }
        guard let rule = rules.object(at: matches[0]) as? SBObject & MailRule else {
            throw Failure(code: "rule_not_found", message: "Apple Mail did not hand back the rule \(name).")
        }
        let before = readBack(app) { rule.enabled }
        var payload: [String: Any] = [
            "status": "ok",
            "protocolVersion": MailCTLInfo.protocolVersion,
            "verb": verb,
            "rule": name,
            "before": before.map { $0 as Any } ?? NSNull(),
        ]
        if before == wanted {
            payload["changed"] = false
            payload["verified"] = true
            payload["after"] = wanted
            payload["code"] = "already_there"
            payload["message"] = "The rule \(name) is already \(wanted ? "on" : "off")."
            return payload
        }
        boundEvents(app, by: request)
        try change(app) { rule.enabled = wanted }
        boundEvents(app, by: request)
        let after = readBack(app) { rule.enabled }
        payload["changed"] = true
        payload["after"] = after.map { $0 as Any } ?? NSNull()
        payload["verified"] = after == wanted
        if after != wanted { payload["status"] = "partial" }
        return payload
    }
}
