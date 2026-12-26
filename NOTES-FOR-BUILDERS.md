# Notes for builders

How Apple Mail stores its data and answers scripting, with the evidence for
each claim. Read this before updating MailCTL for a new macOS. Companion to
`PLAN.md`. Every claim below is tagged **F** (fact: observed
on the reference Mac or read from a system binary) or **I** (inference:
consistent with observations, not yet proven). Change an inference to a fact only with supporting probe results.
Keep personal mail content out of this file.

Reference Mac: macOS 27.0 (26A428), Mail store `~/Library/Mail/V10`,
Envelope Index `properties`: `version 4`, `minor_version 90006`,
`CategorizationVersion 3`, `feature2026_version 1`,
`last_write_framework_version 3901.100.1.1.11`. Probed 2026-09-18.

## Tools used

- `sqlite3 "file:<path>?mode=ro"` for every store read.
- `ipsw dyld extract <DSC> Email EmailDaemon MailUI …` to extract frameworks
  from `/System/Volumes/Preboot/Cryptexes/OS/System/Library/dyld/dyld_shared_cache_arm64e`.
- `nm -gU`, `otool -tV -p <symbol>`, `ipsw macho dump <bin> <vaddr> --addr|--size`,
  `ipsw class-dump <DSC> <dylib> --class <re>`, `strings -n 8`.
- `swift-section dump --uses-system-dyld-shared-cache -n <image> -s types`
  for Swift metadata (thin for these frameworks; the useful surface is ObjC).
- Chained-fixup pointers in extracted images are unslid: add `0x180000000`
  to the low 32 bits to get the cache virtual address.

## Categories

| # | Claim | Tag | Evidence |
| --- | --- | --- | --- |
| C1 | `EMCategoryType` has exactly 4 values, 0–3 | F | `Email` `_EMStringFromCategoryType` (`0x1c904cd2c`): `cmp x0, #4; b.hs <assert>`; table of 4 CFString pointers at `0x1e1f30fe0` |
| C2 | Names 0 `Default`, 1 `Transactions`, 2 `Updates`, 3 `Promotions` | F | Resolved CFStrings from C1's table |
| C3 | Short names 0 `Default`, 1 `Txn`, 2 `Updates`, 3 `Promo` | F | `_EMShortStringFromCategoryType` table at `0x1e1f31048` |
| C4 | UI label for type 0 is "Primary" | F | `MailUI` Swift metadata `AboutCategoriesStatisticsProvider.Statistics` fields `primaryStatistics, transactionStatistics, updatesStatistics, promotionStatistics` in that order; `Email` user-default symbols `…OnboardingPrimary/Transactions/Updates/Promotions` |
| C5 | `EMCategorySubtype` has exactly 9 values, 0–8 | F | `_EMStringFromSubtype` (`0x1c904ce04`): `cmp x0, #9; b.hs <assert>`; table at `0x1e1f31000` |
| C6 | Subtype names 0 `Unknown`, 1 `Personal`, 2 `Promotions`, 3 `Social`, 4 `Transaction`, 5 `News`, 6 `Others`, 7 `Unsupported_Language`, 8 `System_Account` | F | Resolved CFStrings from C5's table |
| C7 | Subtype → type rollup: 2→3, 3→2, 4→1, 5→2, 6→2, 7→0, 8→2; 0 and 1 → 0 | F | `_EMCategoryFromSubtype` (`0x1c904d21c`): `sub x8,x0,#2; cmp x8,#6; b.hi ->ret 0`; 7×u64 table at `0x1c914d8b8` = `3,2,1,2,2,0,2` |
| C8 | Store pairing matches C7 | F | only these pairs occur: `0/1`, `1/4`, `2/3`, `2/5`, `2/6`, `3/2`; every other row is NULL |
| C9 | Migration `others → updates` | F | `EmailDaemon` string `UPDATE message_global_data SET model_category = 2 where model_subcategory == 6;` (`EDUpdateOthersCategoryTypeUpgradeStep`) |
| C10 | `EMCategorizationState`: 1 `Categorized (by model)`, 2 `Temporarily Categorized`, 3 `Categorized (by user)`, 4 `Needs Recategorization`; 0 uncategorized | F | `_EMStringFromCategorizationState`: `sub x8,x0,#1; cmp x8,#3` table at `0x1e1f310f8`; `-[EMCategory isUncategorized]` = `state == 0`; `isUserCategorized` = `state == 3`; `needsRecategorization` = `state == 4` |
| C11 | `EMCategory` ivars: `_isHighImpact`, `_type`, `_subtype`, `_state`; `isPrimary` | F | `ipsw class-dump … --class '^EMCategory$'` |
| C12 | `category_is_temporary` came from the removed `user_category = -1` | F | `EmailDaemon` string `UPDATE message_global_data SET category_is_temporary = 1 WHERE user_category = -1` |
| C13 | `business_categories` holds user sender-category overrides | F | `EmailDaemon` strings `Failed to drop populate business_categories table with existing user overrides`, `Failed to insert business_categories entry for business ID: %lld, category: %@` |
| C14 | `business_addresses.category` mirrors the override at address level | I | non-NULL on the same senders as C13 |
| C15 | Sender-level categorization also touches `senders` | F | `-[EDSenderPersistence moveSender:toCategory:]`, `_moveSendersWithSimpleEmailAddresses:toCategoryType:sync:userInitiated:transactionGeneration:` → `_moveSenderWithSimpleEmailAddresses:toBucket:…` |
| C16 | `senders.bucket` values `{0, 50, 200}`; `200` pairs with `user_initiated = 1` | F (values) / I (meaning) | `200` always pairs with `user_initiated = 1`, the others never. Bucket ↔ category mapping not disassembled |
| C17 | Time-sensitive rows also appear in Primary | F | `MailUI` string "When a message in Transactions, Updates, or Promotions includes time-sensitive information, it will also appear in Primary." and "Messages in %@ that include time-sensitive information will also appear in Primary." |
| C18 | `messages.is_urgent` is the Time-Sensitive marker, maintained by Mail with an hour limit | F | `EmailDaemon` strings `Urgent flag set to %d for objectID`, `Updating isUrgent found %lu messages to clear and %lu messages to restore`, `_EMUserDefaultMessageConsideredUrgentHourLimit`, `generatedSummary.urgent`, `kDecisionTimeSensitiveKey`; `messages.is_urgent` and `message_global_data.urgent` agree |
| C19 | Categorization applies to inbox-scoped rows only | I | every categorized row is an inbox row or a Gmail All Mail row with an Inbox label; some inbox rows are NULL |
| C20 | `mailboxCategories.plist` value `{category 0–3, mailbox x-apple-mail-mailbox://…, ls, lsd}`; `ls`/`lsd` are epoch seconds (2026 range) | F (shape) / I (ls = last seen) | plistlib |

## Store joins and keys

| # | Claim | Tag | Evidence |
| --- | --- | --- | --- |
| K1 | `messages.global_message_id = message_global_data.ROWID` | F | Join via `global_message_id` yields every categorized row; join via `message_global_data.message_id = messages.ROWID` yields none |
| K2 | `message_global_data.message_id` is the same 64-bit hash as `messages.message_id` | F | equal on every row where it is not NULL |
| K3 | `remindMe.plist` keys are `messages.message_id` hashes | F | every key matches a `messages.message_id`; value keys `date`, `display-date`, `message-id` |
| K4 | `conversation_id_message_id.message_id` is the hash, not ROWID | F | Values match the hash column; use `messages.conversation_id` for thread expansion |
| K5 | Inbox membership = `messages.mailbox = inbox` ∪ `labels(message_id, inbox)` | F | On Gmail nearly every inbox message is a `labels` row pointing at the INBOX mailbox, not a physical INBOX row |
| K6 | Mailbox URL host = account directory UUID = `ZACCOUNT.ZIDENTIFIER` | F | every UUID is found in `Accounts4.sqlite` |
| K7 | Dates are Unix epoch seconds | F | the newest `date_received` is right when read as Unix time; the Cocoa reading lands in 2057 |
| K8 | `attachments.attachment_id` is the MIME part id and names the on-disk directory | F | Row `2.2` for a `.partial.emlx` whose HTML part carries `Content-Type: IMAGE/PNG … X-Apple-Content-Length: 502878`; sibling `Attachments/<rowid>/2.2/` layout observed elsewhere |
| K9 | `flags` bit 0 = read, bit 4 = flagged | F | `sum((flags&1)>0) = sum(read)`; `sum((flags&16)>0) = sum(flagged)` |
| K10 | bits 10–15 = attachment count, 63 = none/unknown | F | rows with 63 have no attachment rows; exactly the rows with 1–62 have some, and the count matched on all but one |
| K11 | bit 2 answered, bit 6 draft, bit 8 forwarded, bit 9 redirected | I | Legacy Mail layout; bit 9 never observed; most rows in a Drafts mailbox lack the draft bit (server drafts do not set it) |
| K12 | bits 16–18, 23–25, 33–34 are not the legacy signed/junk bits | F (not legacy) | bits 16 and 17 are set on nearly every row; junk-related distribution differs in Spam mailbox but no clean mapping; leave undecoded |
| K13 | `unsubscribe_type` bitmask 1 mailto, 2 http, 4 one-click | F | `+[EMListUnsubscribeDetector validatedUnsubscribeTypeForHeader:dkimVerified:]`: `cset w23` (mailto present), `mov w9,#2; cinc` (http), `orr x9, x23, #6` (one-click implies http); store values `{0,1,2,3,6,7}` only, never 4 or 5 alone |
| K14 | `listUnsubscribeInfo.plist` keys `L:<list-id>`, `S:<sender>`; values `accepted`/`ignored` | F | plistlib |
| K15 | `generated_summaries.summary` is an NSKeyedArchiver plist with `$top` keys `generatedSummary.topLine`, `generatedSummary.synopsis` | F | `bplist00` magic; plistlib dump shows both `$top` UIDs into `$objects` strings; referenced from `message_global_data.generated_summary` |
| K16 | `events`, `data_detection_results`, `message_metadata`, `protected_message_data`, `local_message_actions`, `ews_folders` are empty on the reference Mac | F | `count(*)` = 0 for each; `events` DDL still present (`start_date, end_date, location, is_all_day, ical_uid, is_response_requested`) |
| K17 | `searchable_messages` tracks CoreSpotlight donation, not FTS | F | DDL: `message_body_indexed`, `reindex_type`, `transaction_id`; no `fts` or `VIRTUAL` in `sqlite_master`; `mdfind -count "kMDItemContentType == 'com.apple.mail.emlx'"` = 0 |
| K18 | `recipients.type` 0 to, 1 cc | F (0,1) / I (2 bcc) | types 0 and 1 occur; no type 2 rows |
| K19 | `flag_color` 1 on exactly the flagged rows | F (value) / I (palette) | `select flag_color, count(*)` against `flagged` |
| K20 | `server_messages.junk_level` 2 = junk | I | level 2 almost always has `set_by_user 0`; level 1 is rare |
| K21 | Roles live in `ZACCOUNT.ZDATACLASSPROPERTIES` (NSKeyedArchiver) | F | String objects include `ArchiveMailboxName, DraftsMailboxName, JunkMailboxName, SentMessagesMailboxName, TrashMailboxName, StoreDraftsOnServer, StoreJunkOnServer, StoreSentMessagesOnServer, StoreTrashOnServer, ShouldUseGmailLabelStores, HasServerDefined{AllMail,Archive,Drafts,Junk,Sent,Trash}Mailbox` |
| K22 | Account types on the reference Mac | F | `com.apple.account.IMAP` and `com.apple.account.OnMyDevice` (holds `Outbox.mbox`, `SendLater.mbox`) |
| K23 | `summaries` is Mail's list preview | I | a few hundred characters each, referenced by `messages.summary`; distinct from `generated_summaries` |
| K25 | `document_id` is present on some rows, `remote_id` on all; `date_last_viewed > 0` is rare | F | counts |
| K26 | An Exchange account saves its special folders in K21's dictionary too, with `InboxMailboxName` and `OutboxMailboxName` besides the other names. `mailboxes`, `ews_folders` and `.mboxCache.plist` carry no role | F (keys) / I (that Mail always fills them) | Disassembly of `Mail.framework` and `EmailCore`, macOS 27.2.1 (26B131); no live Exchange account. An account with no saved names is why MailCTL also knows the folder names by language (`mailctl/engine/folder_names.py`) |

## Filesystem

| # | Claim | Tag | Evidence |
| --- | --- | --- | --- |
| P1 | Path `<account-uuid>/<Folder>.mbox[/<Sub>.mbox]/<store-uuid>/Data/<digits…>/Messages/<N>.emlx` | F | Observed for `[Gmail].mbox/All Mail.mbox/<store-uuid>/Data/<digits…>/Messages/<N>.emlx`; store UUID equals `properties.UUID` |
| P2 | Digit directories = reversed decimal digits of `N // 1000`; none for `N < 1000` | F | `9865` → `Data/9/`; `109000` → `Data/9/0/1/`; `170615` → `Data/0/7/1/` |
| P3 | Attachments at `Data/<digits…>/Attachments/<N>/<part-id>/<filename>` | F | Directory `Attachments/<N>/2.2/…` observed |
| P4 | emlx framing: 10-char space-padded byte count + `\n`, RFC 822 bytes, XML plist trailer with `conversation-id`, `date-last-viewed`, `date-received`, `flags`, `remote-id` | F | Parsed two files; trailer `flags` equals the row's `messages.flags` |
| P5 | `.partial.emlx` keeps body text and cuts large parts, marking them `X-Apple-Content-Length` | F | More partial than full files in All Mail; a sampled partial has `TEXT/PLAIN` + `TEXT/HTML` intact and an `IMAGE/PNG` part with `X-Apple-Content-Length` |
| P6 | Per-mailbox `Info.plist` keys: `MailboxID`, `MailboxName`, optional IMAP sync fields; no role attribute | F | census of every file |
| P7 | `MailData/BiomeStream/mailIntelligence/` holds 1 MiB binary segments | F | not decoded |
| P8 | `VIPs.plist` is an empty dictionary on the reference Mac; `VIPMailboxes.plist` keyed by UUID → `{MailboxUnreadCount}` | F | plistlib |
| P9 | `com.apple.mail` prefs expose `FlagNames`, `FlagColorToDisplay`, `CategoriesEnabledByDefault`, `MailSections`, `Favorites`; no `MailAccounts` key | F | `defaults read` key census; Mail is sandboxed so the on-disk plist is in its container |

## Write transport

| # | Claim | Tag | Evidence |
| --- | --- | --- | --- |
| W1 | `Email.framework` exposes the write actions | F | `nm -gU Email`: `EMMessageFlagChangeAction`, `EMMessageTransferAction`, `EMMessageDeleteAction`, `EMMessageReadLaterAction`, `EMMessageFollowUpAction`, `EMMessageCategoryChangeAction`, `EMMessageCategoryFeedbackAction`, `EMModifyHighImpactAction`, `EMUnsubscribeAction`, `EMSenderBlockingAction`, `EMCreateMailboxChangeAction`, … |
| W2 | They are served by `maild` over Mach service `com.apple.email.maild` | F | `/System/Library/LaunchAgents/com.apple.email.maild.plist` `MachServices`; binary `/System/Library/PrivateFrameworks/EmailDaemon.framework/Versions/A/maild` |
| W3 | `maild` rejects clients without `com.apple.private.email` or `com.apple.mobilemail.mailservices` | F | `EmailDaemon` `-[EDServer listener:shouldAcceptNewConnection:]`: two entitlement lookups (cfstring refs at `0x1c85c6254` and `0x1c85c628c`) resolving to CFStrings at `0x1ede0d880` (`com.apple.private.email`) and `0x1ede0d8a0` (`com.apple.mobilemail.mailservices`); the `.cold.1` failure path logs "connection rejected because of missing entitlement" |
| W4 | Mail.app holds `com.apple.private.email` | F | `codesign -d --entitlements - /System/Applications/Mail.app` |
| W5 | A development-signed helper cannot carry those entitlements with AMFI on | F (platform rule) | Apple-private entitlements require Apple provisioning; not a MailCTL choice |
| W6 | `local_message_actions` + `action_*` is Mail's own pending-action queue | F (shape) | DDL; 0 rows; inserting would be a SQL write and is forbidden |

Possible read-only probe after a macOS update (requires a separate diagnostic): attempt `NSXPCConnection(machServiceName: "com.apple.email.maild")`
with a trivial `ping` proxy call, expect invalidation, report
`probe: "rejected"`. If it ever succeeds, stop and update `PLAN.md`
before writing anything.

### The second transport: Apple Events to Mail (measured 2026-09-22)

W1–W6 are about `maild`. Mail's own scripting interface is a second write
path, and a third party can reach it. All of the following was measured on
the reference Mac against a live iCloud account and a live Gmail account.

| # | Claim | Tag | Evidence |
| --- | --- | --- | --- |
| A1 | Mail's scripting dictionary has no `archive` verb | F | `sdef /System/Applications/Mail.app`: the whole verb list is `GetURL, bounce, check for new mail, delete, duplicate, extract address/name from, forward, import Mail mailbox, mailto, move, perform mail action with messages, redirect, reply, send, synchronize` |
| A2 | `message` does not respond to the Standard Suite `move` | F | `sdef` lists only `open, bounce, forward, redirect, reply` under the `message` class; a `move(to:)` through ScriptingBridge returned cleanly and moved nothing |
| A3 | Filing a message is a write to its `mailbox` property | F | `sdef` declares `mailbox` writable on `message`; setting it moved the message on the iCloud account, INBOX → Archive and back |
| A4 | On a Gmail account, setting `mailbox` **adds a label** and removes none | F | After `move … --mailbox Example` the message was in both INBOX and Example, and the index listed both labels |
| A5 | Setting `mailbox` to All Mail on a Gmail message is a no-op | F | Mail already reports every Gmail message's `mailbox` as `All Mail`, so the assignment changes nothing; sourcing the message from the Example view and assigning All Mail also left Example in place |
| A6 | Mail accepts a `flag index` and then ignores it | F | Set on both accounts and read back unchanged by Mail; `flag_color` in the Envelope Index stayed 1, and the `.emlx` trailer was byte-identical for red, green and purple. So MailCTL sets the flag and leaves the colour to Mail |
| A7 | A moved message gets a new Envelope Index row | F | `info <id>` fails on the id that was passed to `move`; the message is found again under a new ROWID |
| A8 | Verifying a move by searching the destination is unusable on a large store | F | Asking Mail to find one message in a large All Mail ran past 55 s. MailCTL verifies against the *source* mailbox instead |
| A9 | `sdp`-generated `Mail.h` does not link from Swift | F | The generated `@interface MailAccount` and friends have no class symbols at runtime: linking fails with `_OBJC_CLASS_$_MailAccount undefined`. `tools/regenerate_mail_header.py` rewrites every class to a `@protocol` and declares `SBObject` conformance |
| A10 | The conformance category must have an `@implementation`, not just a header | F | With the category declared in the header alone, every `as?` cast failed silently and the host reported zero accounts with `status: ok`. An empty `@implementation SBObject (MailCTLScripting) @end` is what makes `conformsToProtocol:` answer at runtime |
| A11 | Bridging `SBApplication.lastError()` into Swift crashes the host | F | Crash report: `swift_dynamicCast` → `tryDynamicCastNSErrorObjectToValue` → `-[NSProxy isKindOfClass:]` → `___forwarding___` trap. ScriptingBridge returns proxies, and a Swift dynamic cast messages them. So the host never asks for `lastError` from Swift: the error code is read in Objective-C (see A17), and the ObjC helpers return typed objects so Swift never casts one |
| A12 | Mail's `id` for a message is its Envelope Index ROWID | F | `«class mssg» id <row>` returned the message stored at that ROWID, and the same held for an iCloud row and for both rows of a Gmail draft. In AppleScript `message id <row>` is a syntax error (-2741), because `message id` is also the name of the header property |
| A13 | Mail resolves that id across its whole library, whichever mailbox the reference names, as long as that mailbox exists | F | An iCloud INBOX message, named by its row, answered through iCloud's Archive, through the Gmail account's INBOX, and through the application's inbox; through a mailbox called `Nope` it answered nothing. Its `mailbox` still read INBOX. So a lookup by row cannot show that a message left a mailbox, and move verification stays a `whose` search of the source |
| A14 | A lookup by row costs one Apple Event | F | 10 to 60 ms per message on both accounts, against 2.5 to 3.5 s for the `whose` search on the Gmail account, most of it walking the mailbox tree. The client sends the row as `rowid` and the host checks the Message-ID before it changes anything |
| A15 | A reference Mail cannot resolve reads as nil, and its error lands on the object that sent the event, never on the application | F | Account index 999 read nil with -1719 in the account's own `lastError`; mailbox `All Mail` and message id 999999999 read nil with -1728 in theirs. The application's `lastError` stayed 0 every time, and a `count` of the bad mailbox's messages kept its error nowhere at all |
| A16 | A mailbox reference by name takes the server path, not the name Mail shows | F | `mailbox "[Gmail]/All Mail" of account "Google"` resolves and reads its `name` as `All Mail`; `mailbox "All Mail"` fails with -1728 |
| A17 | A delegate on the application hears every failed event, from any object reached through it | F | With `eventDidFail:withError:` implemented, the four failures in A15 each called it once, the `count` included, and the successful reads after them did not. Returning nil from it leaves each call's result as it was, and nothing raised either way. The host installs one (`MailCTLRecordEventErrors`), reads it with `MailCTLTakeEventError`, clears it before each change, and treats a read-back that failed as unverified rather than as its zero value, which for `unflag` and `mark-unread` is the state the change wanted |
| A18 | `message id` in Mail's scripting is not always the `Message-ID` header | F | macOS 26.5.2, messages made for the test: with a `Resent-Message-ID` header Mail returns that one, and for `<<id>>` it drops both pairs of brackets. The Envelope Index keeps `Message-ID` as written. Over 3,500 other messages compared equal. `whose message id is` searches Mail's value (issue #5) |
| A19 | A moved message's new row is in the Envelope Index before Mail answers the move | F | macOS 26.5.2, IMAP and On My Mac: the row was there 0.78 to 0.91 s after the start, Mail's answer came at 0.82 to 0.98 s |
| A20 | On Exchange, Mail can accept a move and file the message nowhere | I | Issue #4, macOS 26: the source had lost it, the index had no row in the destination, and Mailbox > Rebuild brought it back. No Exchange account was available to repeat it, so the check in `writes._confirm_arrival` is tested on recorded shapes only |

**Consequence for `archive` and `move`.** They are refused on an account
whose mailboxes are Gmail labels, with `code: "gmail_label_store"`. A4
and A5 are why: the message would be left in two places. `mailctl
accounts --json` reports `gmailLabelStores` per account. The only
mechanism known to remove a Gmail INBOX label is clicking Mail's own
`Message ▸ Archive` menu item, which needs an Accessibility grant, an
open message viewer, the frontmost window, and the target message
selected. MailCTL does not do that, and PLAN.md rules it out.

### Drafts, replies and forwards (measured 2026-09-26, macOS 27.0)

All against the live iCloud account on the reference Mac, through the
Capability Host, with test drafts addressed to the owner.

| # | Claim | Tag | Evidence |
| --- | --- | --- | --- |
| D1 | `reply` or `forward` without a window writes no text | F | The saved reply's text/plain and HTML bodies were empty; the headers were complete. Mail writes the quoted original only into a compose window |
| D2 | Mail's reply sets the subject, Reply-To-first recipients and threading headers | F | Reply to a newsletter with `Reply-To: info@…` and `From: news@…` went to `info@…`, subject `Re: …`, `In-Reply-To` and `References` naming the original |
| D3 | Reply All keeps an alias Mail does not list for the account | F | The original arrived at an iCloud alias; Mail's iCloud account does not list that address, and the reply kept it in Cc. iCloud stamps `Original-Recipient: rfc822;<address>` on delivery, which is how MailCTL knows the address is the reader's |
| D4 | Replying to a message in Drafts stops Mail's scripting | F | Mail's main thread sat in the scripting handler's nested run loop while two `ComposeBackEnd_Scripting` operations waited on futures that never resolved; every later Apple Event timed out until Mail was quit. A reply to an ordinary message took 0.8 s |
| D5 | Any change to a forward's content drops the attachments Mail carried into it | F | Forward with no text: attachment present, byte-identical. Setting `content`, or inserting a paragraph at the start of it, left none. MailCTL copies the original's attachments out with `attachments --save` and attaches the copies |
| D6 | `make new attachment` with a file URL the host sends works for a sandboxed Mail | F | Mail's sandbox allows only Downloads, Documents and its own folders, yet a file in `~/Library/Application Support/MailCTL/staging` attached, and its sha256 read back from the saved draft matched the source |
| D7 | Text set over an Apple Event is saved inside a quote block, and recipients can see it | F | The HTML part carries the text inside `<div class="Apple-Mail-URLShareWrapperClass"><blockquote type="cite" style="border-left-style: none; …">`, for `draft-create`, a reply and a forward alike. The draft's text/plain part is empty; on sending, Mail fills it with `> ` before every line and leaves the HTML as it was (macOS 26.5.2, received by a test server). Mail's dictionary has a hidden, write-only `html content` property, marked deprecated. It still works, and its HTML lands in the same quote block, even HTML that closes the block early (26.5.2 and 27.2.1). In Mail, Select All, then Format > Quote Level > Decrease takes the text out of it, and the sent copies were clean: a new draft went out as text/plain only, and a reply kept only its own `> ` lines |
| D8 | `close saving yes` after `save` keeps exactly one draft | F | One draft per subject afterwards; without the close, Mail kept an invisible compose window open |
| D9 | `make new mailbox` accepts a nested path and `enabled` on a rule reads back | F | `MailCTL Test` and `MailCTL Test/Nested` in On My Mac; a rule, off → on → off, each read back. The Envelope Index did not list the new, empty mailboxes |
| D10 | After a run of scripted drafts, Mail can take up to a minute to quit | F | A normal quit left Mail's main thread in a scripting handler while two `ComposeBackEnd_Scripting` operations waited on futures, the same stack as D4. Unlike D4 they had a deadline: Mail quit on its own within a minute, with no crash report. Seeing this stack is not by itself a deadlock |
| D11 | Importing a message MailCTL wrote itself does not avoid the quote block of D7 without leaving a mailbox behind | F | Tested on macOS 26.5.2, and only expected on macOS 27. `import Mail mailbox` put every import in a new top-level mailbox (`Import`, `Import-2`, `Import-3`, …). The message can be moved to Drafts, but the mailbox stays: `delete` and `move` on it fail with -10000, renaming it to an existing name does nothing, and restarting Mail does not clear it. An `.eml` file opens as a received message, even with `X-Unsent` or `X-Uniform-Type-Identifier: com.apple.mail-draft`. In Mail 27.2.1 the command still takes only a file. Try again if Apple adds a way to choose the destination mailbox or to delete one |
| D12 | A new empty mailbox is not in the Envelope Index until a message is filed in it | F | macOS 26.5.2, IMAP and On My Mac: Mail lists it, `.mboxCache.plist` has it, the `mailboxes` table does not. So its absence proves nothing there, and `mailbox-create` keeps Mail's answer |
| D13 | On Exchange, `make new mailbox` with `Parent/Child` makes `Parent/Parent/Child` on this Mac only | I | Issue #4. `mailbox-create` refuses a nested path on an `ews:` account and needs the index to have a top-level one |

## Performance measurements (raw `sqlite3`, warm cache)

Measured 2026-09-18 on a store of more than 100,000 messages. These time
the SQL alone, not a `mailctl` command, and are not a promise.

| Query | Time |
| --- | --- |
| Inbox 50 with subject, sender, category, labels joins | 6 ms |
| Category 1 newest 50 | 7 ms |
| `subjects.subject LIKE '%…%'` | 23 ms |
| `addresses.address LIKE '%…%'` | 13 ms |

## Open questions

1. `senders.bucket` ↔ `EMCategoryType` mapping (C16). Disassemble
   `-[EDSenderPersistence _moveSenderWithSimpleEmailAddresses:toBucket:sync:userInitiated:transactionGeneration:]`
   and its caller for the constant table.
2. `flag_color` palette order (K19). Still open for *reading* a colour
   Mail set. Setting one is answered and closed by A6: the colour cannot
   be written over an Apple Event, so it cannot be probed that way
   either.
3. `messages.type = 5` (a few rows, all in All Mail). Check
   `EFPropertyKey_*` names in `Email` for a message-type enum.
4. `VIPs.plist` populated shape (P8). Needs a Mac with VIPs or a scratch
   VIP added by the user; decode without changing anything.
5. `events` and `data_detection_results` populated shapes (K16). Empty
   here; DDL is known; decoders must accept zero rows.
