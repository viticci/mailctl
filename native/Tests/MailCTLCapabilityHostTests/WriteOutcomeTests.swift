import Foundation
import Testing

@testable import MailCTLCapabilityHost

/// What the host says about a change it could not confirm. No test here sends
/// an Apple Event: these are the decisions made on a result Mail already gave.
@Suite struct WriteOutcomeTests {
    // MARK: - What an Apple Event error proves

    @Test func noErrorIsNoFailure() {
        #expect(WriteOutcome.eventFailure(0) == nil)
    }

    @Test(arguments: [(-1743, "automation_denied"), (-1744, "automation_undetermined"), (-600, "mail_not_running")])
    func anEventMacOSNeverDeliveredChangedNothing(status: Int, code: String) {
        #expect(WriteOutcome.eventFailure(status) == .init(code: code, mayHaveActed: false))
    }

    @Test func aTimeoutLeavesTheOutcomeOpen() {
        #expect(WriteOutcome.eventFailure(-1712) == .init(code: "mail_timeout", mayHaveActed: true))
    }

    /// -609 is a connection that broke mid-event, -10000 Mail's general
    /// failure, -1728 a missing object, and -1 an error with no number.
    @Test(arguments: [-609, -10000, -1728, -1])
    func anErrorMailAnsweredWithLeavesTheOutcomeOpen(status: Int) {
        #expect(WriteOutcome.eventFailure(status) == .init(code: "mail_refused", mayHaveActed: true))
    }

    // MARK: - How a failure is written into an answer

    @Test func aFailureThatProvesNothingChangedKeepsItsCode() {
        let told = WriteOutcome.wire(code: "message_not_found", mayHaveActed: false)
        #expect(told.code == "message_not_found" && told.cause == nil)
    }

    @Test func anOpenOutcomeIsNamedUnknownWithItsCause() {
        let told = WriteOutcome.wire(code: "mail_refused", mayHaveActed: true)
        #expect(told.code == "outcome_unknown" && told.cause == "mail_refused")
    }

    /// An older build treats this one code as unknown, so it keeps its name.
    @Test func aTimeoutKeepsTheCodeOlderClientsKnow() {
        let told = WriteOutcome.wire(code: "mail_timeout", mayHaveActed: true)
        #expect(told.code == "mail_timeout" && told.cause == nil)
    }

    // MARK: - One message's row

    @Test func aTimedOutRowIsNullNeverFalse() {
        let row = WriteOutcome.failedRow(code: "mail_timeout", message: "slow", mayHaveActed: true)
        #expect(row["changed"] is NSNull)
        #expect(row["code"] as? String == "mail_timeout")
        #expect(row["message"] as? String == "slow")
    }

    @Test func aRowMailAnsweredWithAnErrorIsUnknownToo() {
        let row = WriteOutcome.failedRow(code: "mail_refused", message: "error -10000", mayHaveActed: true)
        #expect(row["changed"] is NSNull)
        #expect(row["code"] as? String == "outcome_unknown")
        #expect(row["cause"] as? String == "mail_refused")
    }

    @Test func aRowThatWasNeverChangedSaysFalse() {
        let row = WriteOutcome.failedRow(code: "message_not_found", message: "gone", mayHaveActed: false)
        #expect(row["changed"] as? Bool == false)
        #expect(row["code"] as? String == "message_not_found")
        #expect(row["cause"] == nil)
    }

    @Test func aRowNeverSentSaysNotAttempted() {
        let row = WriteOutcome.notAttemptedRow()
        #expect(row["changed"] as? Bool == false)
        #expect(row["code"] as? String == "not_attempted")
    }

    // MARK: - A draft that failed after Mail made its outgoing message

    /// Mail would not remove a recipient from a reply to all, and then
    /// confirmed closing the reply unsaved. Mail autosaves an open draft,
    /// and the close does not delete a copy already saved, so this is
    /// still unknown. The cause says the close was confirmed.
    @Test func aFailedStepWhoseCleanupMailConfirmedMayStillHaveLeftADraft() {
        let told = WriteOutcome.draftFailure(code: "mail_refused", message: "Mail said no.", closeStatus: 0)
        #expect(told.mayHaveActed)
        #expect(told.message.hasPrefix("Mail said no."))
        #expect(told.message.contains("Look in Drafts"))
        let wire = WriteOutcome.wire(code: told.code, mayHaveActed: told.mayHaveActed)
        #expect(wire.code == "outcome_unknown" && wire.cause == "draft_discarded")
    }

    /// Whatever stopped the draft, a timeout included: the host never
    /// answers the code `draft_discarded`, which a client could take for
    /// proof.
    @Test(arguments: ["mail_refused", "mail_timeout", "automation_denied", "mail_not_running"])
    func aConfirmedCloseIsNeverACodeOfItsOwn(code: String) {
        let told = WriteOutcome.draftFailure(code: code, message: "It failed.", closeStatus: 0)
        let wire = WriteOutcome.wire(code: told.code, mayHaveActed: told.mayHaveActed)
        #expect(wire.code == "outcome_unknown" && wire.cause == "draft_discarded")
    }

    /// The second: the cleanup itself failed. -1712 is a close Mail never
    /// answered, -10000 one it refused, -600 a Mail that has gone.
    @Test(arguments: [-1712, -10000, -600])
    func aFailedStepWhoseCleanupWasNotConfirmedMayHaveLeftADraft(closeStatus: Int) {
        let told = WriteOutcome.draftFailure(code: "mail_refused", message: "Mail said no.", closeStatus: closeStatus)
        #expect(told.mayHaveActed)
        #expect(told.message.contains("Drafts"))
        let wire = WriteOutcome.wire(code: told.code, mayHaveActed: told.mayHaveActed)
        #expect(wire.code == "outcome_unknown" && wire.cause == "mail_refused")
    }

    /// Even a failure that changed nothing by itself: the message it was
    /// meant for is still open in Mail unless the close is confirmed.
    @Test func cleanupDecidesWhateverTheFirstFailureWas() {
        let told = WriteOutcome.draftFailure(code: "automation_denied", message: "Not allowed.", closeStatus: -1743)
        #expect(told.mayHaveActed)
        #expect(WriteOutcome.wire(code: told.code, mayHaveActed: true).cause == "automation_denied")
    }

    /// A refusal macOS answered for a step after Mail made the outgoing
    /// message stops that step only, and the answer says a draft may exist.
    /// Its words must not also say nothing was changed. Before Mail made the
    /// message, they still do.
    @Test(arguments: [-1743, -1744, -600])
    func aRefusalAfterTheDraftExistedDoesNotSayNothingChanged(status: Int) throws {
        let failed = try #require(WriteOutcome.eventFailure(status))
        let late = WriteOutcome.eventFailureMessage(failed, status: status, draftStarted: true)
        let told = WriteOutcome.draftFailure(code: failed.code, message: late, closeStatus: status)
        #expect(!told.message.contains("nothing was changed"))
        #expect(told.message.contains("not carried out") && told.message.contains("Look in Drafts"))
        let early = WriteOutcome.eventFailureMessage(failed, status: status, draftStarted: false)
        #expect(early.contains("nothing was changed"))
    }

    @Test func aTimedOutStepWhoseCleanupAlsoFailedStaysATimeout() {
        let told = WriteOutcome.draftFailure(code: "mail_timeout", message: "Slow.", closeStatus: -1712)
        #expect(told.mayHaveActed)
        #expect(WriteOutcome.wire(code: told.code, mayHaveActed: true).code == "mail_timeout")
    }

    @Test func aSaveThatTimedOutIsNotClosedUnsaved() {
        #expect(!WriteOutcome.closesAfterFailedSave("mail_timeout"))
        #expect(WriteOutcome.closesAfterFailedSave("mail_refused"))
        #expect(WriteOutcome.closesAfterFailedSave("automation_denied"))
    }

    @Test func theErrorAnswerCarriesTheCause() {
        let unknown = HostError.mailBridge("outcome_unknown", "Mail said no.", cause: "mail_refused").jsonObject()
        #expect(unknown["code"] as? String == "outcome_unknown")
        #expect(unknown["cause"] as? String == "mail_refused")
        let plain = HostError.mailBridge("mail_not_running", "Open Mail.", cause: nil).jsonObject()
        #expect(plain["cause"] == nil)
    }

    // MARK: - A client that does not read unknown outcomes

    /// Every verb a `mailEvent` carries.
    static let writeVerbs = [
        "mark-read", "mark-unread", "flag", "unflag", "archive", "move",
        "draft-create", "reply-draft", "forward-draft",
        "mailbox-create", "rule-enable", "rule-disable",
    ]

    /// An older build sends exactly these fields and no `outcomes`.
    @Test(arguments: writeVerbs)
    func aRequestThatDoesNotDeclareOutcomesIsNotRead(verb: String) {
        let request: [String: Any] = ["protocolVersion": 1, "operation": "mailEvent", "verb": verb, "deadlineEpoch": 1.0]
        #expect(!WriteOutcome.clientReadsOutcomes(request))
    }

    @Test(arguments: writeVerbs)
    func aRequestThatDeclaresThisContractIsRead(verb: String) {
        #expect(WriteOutcome.clientReadsOutcomes(["verb": verb, "outcomes": 2]))
    }

    @Test func onlyAWholeNumberAtLeastThisContractCounts() throws {
        // As the values arrive: decoded from JSON, not written in Swift.
        let json = #"{"old": 1, "now": 2, "later": 3, "text": "2", "flag": true, "half": 2.5, "none": null}"#
        let values = try #require(try JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any])
        let read = values.mapValues { WriteOutcome.clientReadsOutcomes(["outcomes": $0]) }
        #expect(read == ["old": false, "now": true, "later": true, "text": false, "flag": false, "half": false, "none": false])
    }

    /// The refusal comes before MailBridge sees the request. The verb here
    /// is one MailBridge refuses without asking Mail anything, so this test
    /// cannot reach Mail whichever way it goes.
    @Test func theHostRefusesAChangeFromAnOlderClientBeforeAnythingElse() {
        let old: [String: Any] = ["protocolVersion": 1, "operation": "mailEvent", "verb": "not-a-verb"]
        #expect { try HostRuntime.handle(old) } throws: { error in
            (error as? HostError)?.code == "client_outdated"
        }
        var new = old
        new["outcomes"] = 2
        #expect { try HostRuntime.handle(new) } throws: { error in
            (error as? HostError)?.code == "invalid_argument"
        }
    }

    /// What a client from an older build is handed: an error in the protocol it reads,
    /// with a code it does not retry, and words that say what to do.
    @Test func theRefusalSaysTheClientIsOlderAndWhatToDo() {
        let answer = HostError.clientOutdated.jsonObject()
        #expect(answer["status"] as? String == "error")
        #expect(answer["protocolVersion"] as? Int == 1)
        #expect(answer["code"] as? String == "client_outdated")
        #expect(answer["results"] == nil)
        let message = answer["message"] as? String ?? ""
        #expect(message.contains("older than MailCTL Capability Host"))
        #expect(message.contains("nothing in Mail changed"))
        #expect((answer["fix"] as? String ?? "").contains("Reconnect"))
    }

    /// The client uses this to tell this host's errors from an older host's.
    @Test func everyAnswerToAChangeNamesTheOutcomeContract() {
        #expect(HostError.mailBridge("automation_denied", "No.", cause: nil).jsonObject()["outcomes"] as? Int == 2)
        #expect(HostError.clientOutdated.jsonObject()["outcomes"] as? Int == 2)
        // Not the errors of other operations.
        #expect(HostError.fullDiskAccess.jsonObject()["outcomes"] == nil)
    }

    // MARK: - A saved draft Mail did not confirm closing

    @Test func aConfirmedCloseOfASavedDraftChangesNothingInTheAnswer() {
        let saved: [String: Any] = ["status": "ok", "created": true, "verified": true]
        let told = WriteOutcome.afterClosingSavedDraft(saved, closeStatus: 0)
        #expect(told["status"] as? String == "ok" && told["warnings"] == nil)
    }

    /// -1712 is a close Mail never answered, -10000 one it refused.
    @Test(arguments: [-1712, -10000])
    func anUnconfirmedCloseOfASavedDraftIsAWarningNotAFailure(closeStatus: Int) {
        let saved: [String: Any] = ["status": "ok", "created": true, "verified": true]
        let told = WriteOutcome.afterClosingSavedDraft(saved, closeStatus: closeStatus)
        // The draft exists: the caller must not make another.
        #expect(told["created"] as? Bool == true)
        #expect(told["verified"] as? Bool == true)
        #expect(told["status"] as? String == "partial")
        let warnings = told["warnings"] as? [String] ?? []
        #expect(warnings.count == 1 && warnings[0].contains("did not confirm closing"))
        #expect(warnings[0].contains("\(closeStatus)"))
    }

    @Test func theCloseWarningJoinsTheOthers() {
        let saved: [String: Any] = ["status": "partial", "created": true, "verified": false, "warnings": ["The draft is missing attachments: a.pdf."]]
        let told = WriteOutcome.afterClosingSavedDraft(saved, closeStatus: -10000)
        #expect((told["warnings"] as? [String])?.count == 2)
        #expect(told["status"] as? String == "partial" && told["verified"] as? Bool == false)
    }

    // MARK: - Which draft is the one just saved

    @Test func theNewDraftIsTheOneThatWasNotThereBefore() {
        #expect(WriteOutcome.savedDraft(subject: "Plans", earlier: [5], now: [5, 9]) == .found(9, new: 1))
        #expect(WriteOutcome.savedDraft(subject: "Plans", earlier: [], now: [9, 12]) == .found(12, new: 2))
    }

    /// Mail did not answer the listing made before
    /// the save. Draft 5 is older and has the same subject. It used to be
    /// taken for a new one, because a failed listing read as an empty one.
    @Test func withoutTheListFromBeforeAnOlderDraftIsNeverReportedAsTheNewOne() {
        for now: Set<Int>? in [[5], [5, 9], [], nil] {
            guard case .unverifiable(let note) = WriteOutcome.savedDraft(subject: "Plans", earlier: nil, now: now) else {
                Issue.record("a draft was picked with no list from before the save")
                continue
            }
            #expect(note.hasPrefix("Mail saved the draft."))
            #expect(note.contains("cannot tell the new draft from an older one"))
        }
    }

    @Test func aDraftNotListedYetIsAskedForAgain() {
        guard case .pending(let notYet) = WriteOutcome.savedDraft(subject: "Plans", earlier: [5], now: [5]),
              case .pending(let unanswered) = WriteOutcome.savedDraft(subject: "Plans", earlier: [5], now: nil) else {
            Issue.record("expected both to be pending")
            return
        }
        #expect(notYet.contains("has not appeared in Drafts yet"))
        // Mail not answering is not the same as Mail listing nothing new.
        #expect(unanswered.contains("did not answer"))
    }

    @Test func aDraftWithNoSubjectIsNeverLookedUp() {
        guard case .unverifiable(let note) = WriteOutcome.savedDraft(subject: "", earlier: [], now: [9]) else {
            Issue.record("a draft with no subject was looked up")
            return
        }
        #expect(note.contains("no subject"))
    }

    // MARK: - What a saved draft carries

    static func parts(found: [String]?, asked: [String] = []) -> [WriteOutcome.DraftPart] {
        [
            .init(key: "to", what: "To recipients", asked: asked, found: found),
            .init(key: "cc", what: "Cc recipients", asked: [], found: found),
            .init(key: "bcc", what: "Bcc recipients", asked: [], found: found),
            .init(key: "attachments", what: "attachments", asked: [], found: found),
        ]
    }

    /// A reply that asked for nothing extra, and Mail
    /// answered none of the read-back. That used to be `verified: true`.
    @Test func aDraftMailDidNotReadBackIsNotVerifiedEvenWhenNothingExtraWasAsked() {
        let check = WriteOutcome.checkSavedDraft(Self.parts(found: nil))
        #expect(check.problems.count == 4)
        #expect(check.problems.contains("Mail did not say which attachments the draft has."))
        // Null, not left out: the client reads a missing key as an older host.
        #expect(check.filed["attachments"] is NSNull)
        #expect(check.filed.count == 4)
    }

    /// A forward that carries the original's invoice.pdf
    /// and the caller's own, and file names with angle brackets in them. Each
    /// file asked for needs a file of its own, and a file name is not an
    /// address: both used to pass with one of the files lost.
    @Test func aDraftMissingOneOfItsAttachmentsIsNotVerified() {
        func problems(asked: [String], found: [String]) -> [String] {
            WriteOutcome.checkSavedDraft([.init(key: "attachments", what: "attachments", asked: asked, found: found)]).problems
        }
        #expect(problems(asked: ["invoice.pdf", "invoice.pdf"], found: ["invoice.pdf"])
            == ["The draft is missing attachments: invoice.pdf."])
        #expect(problems(asked: ["notes <v2>.txt", "invoice <v2>.pdf"], found: ["notes <v2>.txt"])
            == ["The draft is missing attachments: invoice <v2>.pdf."])
        #expect(problems(asked: ["a.pdf", "a.pdf"], found: ["a.pdf", "b.pdf", "a.pdf"]).isEmpty)
        // The same name decomposed, or in another case, is the same file.
        #expect(problems(asked: ["Résumé.pdf"], found: ["Re\u{301}sume\u{301}.PDF"]).isEmpty)
    }

    /// Mail files a draft before the last files are in it. The draft used to
    /// be read once, at once, and reported as missing files it then held.
    @Test func aSavedDraftIsReadUntilItHoldsEveryFile() {
        let asked = ["one.txt", "two.bin", "large.zip"]
        func problems(_ found: [String]) -> [String] {
            WriteOutcome.checkSavedDraft([.init(key: "attachments", what: "attachments", asked: asked, found: found)]).problems
        }
        func lastProblems(_ readings: [[String]?]) -> [String]? {
            var left = readings
            return WriteOutcome.lastReading(
                keepLooking: { !left.isEmpty }, isComplete: { $0.isEmpty }, read: { left.removeFirst().map(problems) }
            )
        }
        #expect(lastProblems([nil, [], ["one.txt"], asked, []]) == [])
        // A file that never arrives is the only one named.
        #expect(lastProblems([[], ["one.txt"], ["one.txt", "large.zip"]]) == ["The draft is missing attachments: two.bin."])
        #expect(lastProblems([nil, nil]) == nil)
    }

    /// Mail may fold In-Reply-To with nothing on its first line, and a header
    /// block can end its lines with CRLF or CR. Each used to lose the value
    /// or keep a stray space, and a threaded reply read as unthreaded.
    @Test func aFoldedHeaderReadsAsOneValue() {
        let folded = [
            "From: a@b\r\nIn-Reply-To:\r\n <msg@example.com>\r\nSubject: Re: Hi\r\n",
            "From: a@b\nIn-Reply-To:\n <msg@example.com>\nSubject: Re: Hi\n",
            "From: a@b\rIn-Reply-To:\r\t<msg@example.com>\rSubject: Re: Hi\r",
        ]
        for headers in folded {
            #expect(WriteOutcome.headerValues("In-Reply-To", in: headers) == ["<msg@example.com>"])
        }
        #expect(WriteOutcome.headerValues("References", in: "References: <a@x>\r\n <b@y>\r\n") == ["<a@x> <b@y>"])
    }

    @Test func aDraftMailReadBackInFullHasNoProblems() {
        let check = WriteOutcome.checkSavedDraft(Self.parts(found: ["ada@example.test"], asked: ["Ada <ada@example.test>"]))
        #expect(check.problems.isEmpty)
        #expect(check.filed["attachments"] as? [String] == ["ada@example.test"])
        let short = WriteOutcome.checkSavedDraft(Self.parts(found: [], asked: ["ada@example.test"]))
        #expect(short.problems == ["The draft is missing To recipients: ada@example.test."])
    }

    // MARK: - Which message this is (issue #5)

    /// Mail's id is the header's in all but a few messages, so the headers are not read.
    @Test(arguments: [("<a@x>", "a@x"), ("a@x", "<A@X>"), ("<<a@x>>", "a@x"), ("<<a-С@x>>", "a-Ð¡@x")])
    func oneMessageIDReadTwoWaysIsTheSameMessage(asked: String, mails: String) {
        var reads = 0
        #expect(WriteOutcome.sameMessage(asked: asked, mails: mails) { reads += 1; return nil })
        #expect(reads == 0)
    }

    @Test func aMessageSentAgainIsKnownByItsOwnMessageID() {
        let headers = "Resent-Message-ID: <gateway@relay>\r\nSubject: Hi\r\nMessage-ID:\r\n <a@x>\r\n"
        #expect(WriteOutcome.sameMessage(asked: "<a@x>", mails: "gateway@relay") { headers })
        // The row now holds another message, and it too was sent again.
        #expect(!WriteOutcome.sameMessage(asked: "<b@x>", mails: "gateway@relay") { headers })
    }

    /// Naming the wanted id anywhere but in the first `Message-ID` header proves nothing.
    @Test(arguments: [
        "Message-ID: <b@x>\r\nIn-Reply-To: <a@x>\r\n",
        "Message-ID: <b@x>\r\nMessage-ID: <a@x>\r\n",
        "Resent-Message-ID: <a@x>\r\n",
        "Message-ID: <a@x> <b@x>\r\n",
        "",
    ])
    func anotherMessageIsStillRefused(headers: String) {
        #expect(!WriteOutcome.sameMessage(asked: "<a@x>", mails: "b@x") { headers })
        #expect(!WriteOutcome.sameMessage(asked: "<a@x>", mails: "b@x") { nil })
        #expect(!WriteOutcome.sameMessage(asked: "<>", mails: "<>") { headers })
    }

    // MARK: - The caller's time

    @Test func timeIsUpOnlyPastADeadline() {
        let now = Date()
        #expect(!WriteOutcome.timeIsUp(nil, now: now))
        #expect(!WriteOutcome.timeIsUp(now.addingTimeInterval(5), now: now))
        #expect(WriteOutcome.timeIsUp(now.addingTimeInterval(-1), now: now))
    }

    // MARK: - A batch

    @Test func aTimeoutStopsTheBatchAndAnErrorDoesNot() {
        #expect(WriteOutcome.stopsBatch("mail_timeout"))
        #expect(WriteOutcome.stopsBatch("mail_unavailable"))
        #expect(!WriteOutcome.stopsBatch("mail_refused"))
        #expect(!WriteOutcome.stopsBatch("message_not_found"))
    }

    /// Mail quitting, or Automation revoked, in the middle of a batch. A
    /// lookup used to report those as "no such message"; now each stops the
    /// lookup and the batch, and changed nothing. Any other error is one
    /// mailbox answering for itself, and the lookup goes on.
    @Test func aLookupStopsOnlyWhenMailCannotBeAsked() {
        let stops: [(Int, String)] = [
            (-1712, "mail_unavailable"), (-600, "mail_not_running"),
            (-1743, "automation_denied"), (-1744, "automation_undetermined"),
        ]
        for (status, code) in stops {
            #expect(WriteOutcome.lookupFailure(status) == .init(code: code, mayHaveActed: false))
            #expect(WriteOutcome.stopsBatch(code))
            let row = WriteOutcome.failedRow(code: code, message: "", mayHaveActed: false)
            #expect(row["changed"] as? Bool == false)
        }
        for status in [0, -1728, -10000, -609, -1] {
            #expect(WriteOutcome.lookupFailure(status) == nil)
        }
    }

    /// One message timed out, and the next was never sent.
    @Test func aTimedOutMessageThenOneNeverSentIsOneUnknownAndNoneChanged() throws {
        let rows = [
            WriteOutcome.failedRow(code: "mail_timeout", message: "slow", mayHaveActed: true),
            WriteOutcome.notAttemptedRow(),
        ]
        let summary = WriteOutcome.summary(of: rows)
        #expect(summary.status == "error")
        #expect(summary.changed == 0)
        #expect(summary.unknown == 1)
        // As it goes out: JSON null for the first, false for the second.
        let data = try JSONSerialization.data(withJSONObject: ["results": rows], options: [.sortedKeys])
        let text = try #require(String(data: data, encoding: .utf8))
        #expect(text.contains(#""changed":null,"code":"mail_timeout""#))
        #expect(text.contains(#""changed":false,"code":"not_attempted""#))
    }

    @Test func changedAndAlreadyThereAreSettledAndUnknownIsNot() {
        let changed: [String: Any] = ["changed": true, "verified": true]
        let there: [String: Any] = ["changed": false, "code": "already_there"]
        let open = WriteOutcome.failedRow(code: "mail_timeout", message: "slow", mayHaveActed: true)
        #expect(WriteOutcome.summary(of: [changed, there]).status == "ok")
        let mixed = WriteOutcome.summary(of: [changed, open])
        #expect(mixed.status == "partial" && mixed.changed == 1 && mixed.unknown == 1)
    }

    /// Mail took every change and one did not read back as made.
    @Test func aChangeMailDidNotConfirmMakesTheBatchPartial() {
        let confirmed: [String: Any] = ["changed": true, "verified": true]
        let unconfirmed: [String: Any] = ["changed": true, "verified": false]
        let there: [String: Any] = ["changed": false, "verified": true, "code": "already_there"]
        #expect(WriteOutcome.summary(of: [confirmed, there]).status == "ok")
        let told = WriteOutcome.summary(of: [confirmed, unconfirmed])
        #expect(told.status == "partial" && told.changed == 2 && told.unknown == 0)
    }

    /// A move whose source mailbox MailCTL could not
    /// find carries no `verified` at all, because nobody looked. That is not
    /// a confirmed change either.
    @Test func aChangeNobodyCheckedMakesTheBatchPartial() {
        let unchecked: [String: Any] = ["changed": true, "destination": "Archive"]
        let told = WriteOutcome.summary(of: [unchecked])
        #expect(told.status == "partial" && told.changed == 1 && told.unknown == 0)
    }

    // MARK: - Which account a name means

    /// Mail may know an account under another id than the one MailCTL lists.
    /// The name then decides only when it can mean one account: one in Mail,
    /// and one in MailCTL's list, which also holds accounts turned off in Mail.
    @Test func anAccountIsTakenByNameOnlyWhenOneHasIt() {
        func pick(_ name: String, _ names: [String], unique: Bool = true) -> Int? {
            WriteOutcome.onlyAccount(named: name, in: names, nameIsUnique: unique)
        }
        #expect(pick("Work", ["iCloud", "Work"]) == 1)
        #expect(pick("Google", ["Google", "iCloud", "Google"]) == nil)
        #expect(pick("Google", ["Google", "iCloud"], unique: false) == nil)
        #expect(pick("Work", ["iCloud"]) == nil)
        #expect(pick("Work", ["Work", ""]) == nil)
    }

    // MARK: - Which mailbox a name means

    /// MailCTL reads an account's first 400 mailboxes. An Archive past them
    /// is not seen, and "Projects/Archive" is not what was asked for.
    @Test func aListCutShortAnswersOnlyToAnExactPath() {
        let clients = (1...397).map { "Clients/\($0)" }
        let read = ["INBOX", "Projects", "Projects/Archive"] + clients
        #expect(WriteOutcome.mailboxMatches(for: "Archive", in: read, cutOff: true) == [])
        #expect(WriteOutcome.mailboxMatches(for: "projects/archive", in: read, cutOff: true) == [])
        #expect(WriteOutcome.mailboxMatches(for: "Projects/Archive", in: read, cutOff: true) == [2])
        #expect(WriteOutcome.mailboxMatches(for: "Archive", in: read) == [2])
    }

    /// A path Mail does not have is not filed into a
    /// mailbox that only shares its last segment. A full path in the wrong
    /// case beats a deeper mailbox in the right one. A server prefix Mail
    /// does not show is dropped, and only one: [Gmail], [Google Mail] or INBOX.
    /// Two mailboxes tied on what is left are both returned, so the caller
    /// is told the name is ambiguous.
    @Test func aMailboxNameMatchesOnlyWhatItCanMean() {
        func matches(_ name: String, _ paths: [String]) -> [String] {
            WriteOutcome.mailboxMatches(for: name, in: paths).map { paths[$0] }
        }
        #expect(matches("2025/Receipts", ["Receipts", "2026/Receipts"]) == [])
        #expect(matches("archive", ["Archive", "Projects/archive"]) == ["Archive"])
        #expect(matches("work/receipts", ["Work", "Work/Receipts", "receipts"]) == ["Work/Receipts"])
        #expect(matches("[Gmail]/All Mail", ["INBOX", "All Mail"]) == ["All Mail"])
        #expect(matches("inbox/Receipts", ["INBOX", "Receipts"]) == ["Receipts"])
        #expect(matches("[Gmail]/Old/Receipts", ["Receipts"]) == [])
        #expect(matches("[Google Mail]/Bin", ["INBOX", "Bin"]) == ["Bin"])
        #expect(matches("[2025]/Receipts", ["Receipts"]) == [])
        #expect(matches("[Gmail]/RECEIPTS", ["Receipts", "receipts"]) == ["Receipts", "receipts"])
        #expect(matches("[Gmail]/Receipts", ["Receipts", "receipts"]) == ["Receipts"])
    }

    /// Mail names a message's mailbox by its last segment only. Reached
    /// through the inbox, the source is the path the Envelope Index gave
    /// that ends with that segment, so a nested Receipts is not taken for a
    /// top-level one. Without such a path, the segment is all there is.
    @Test func aMessageFoundThroughTheInboxKeepsItsFullMailboxPath() {
        #expect(WriteOutcome.sourceMailbox(leaf: "Receipts", hints: ["Archive", "2026/Receipts"]) == "2026/Receipts")
        #expect(WriteOutcome.sourceMailbox(leaf: "All Mail", hints: ["[Gmail]/All Mail"]) == "[Gmail]/All Mail")
        #expect(WriteOutcome.sourceMailbox(leaf: "Receipts", hints: ["2026/Old Receipts"]) == "Receipts")
        #expect(WriteOutcome.sourceMailbox(leaf: "", hints: ["Receipts"]) == "")
    }

    // MARK: - Reads

    /// A read the caller stopped waiting for is a timeout, not a broken host:
    /// the client and doctor tell a person not to retry an unhealthy one.
    @Test func aReadPastItsDeadlineIsATimeout() {
        let answer = HostError.timeout("hosted command exceeded its client deadline and was stopped.").jsonObject()
        #expect(answer["code"] as? String == "capability_host_timeout")
        #expect(answer["status"] as? String == "error")
    }

    /// PLAN.md rule 8: the host keeps the client's 48 KiB limit too.
    @Test func hostedArgvOverFortyEightKiBIsRefused() throws {
        let limit = 48 * 1024
        let fits = ["search", String(repeating: "a", count: limit - "search".utf8.count)]
        #expect(try HostedPolicy.validateArgv(fits) == fits)
        // Counted in UTF-8 bytes, as the client counts: "é" is two.
        let over = ["search", String(repeating: "é", count: limit / 2)]
        #expect { try HostedPolicy.validateArgv(over) } throws: { error in
            (error as? HostError)?.code == "invalid_argument"
        }
    }
}
