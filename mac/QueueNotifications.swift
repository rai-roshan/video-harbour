import AppKit
import UserNotifications

final class QueueNotifications: NSObject, UNUserNotificationCenterDelegate {
    static let shared = QueueNotifications()
    private var pending: (String, Bool)?
    var handle: ((String, Bool) -> Void)? {
        didSet {
            if let pending, let handle {
                self.pending = nil
                handle(pending.0, pending.1)
            }
        }
    }
    private var previous: [String: String]?
    private let center = UNUserNotificationCenter.current()

    func configure() {
        center.delegate = self
        let finder = UNNotificationAction(identifier: "finder", title: "Show in Finder", options: .foreground)
        let queue = UNNotificationAction(identifier: "queue", title: "Open Queue", options: .foreground)
        center.setNotificationCategories([
            UNNotificationCategory(identifier: "Complete", actions: [finder], intentIdentifiers: []),
            UNNotificationCategory(identifier: "Failed", actions: [queue], intentIdentifiers: [])
        ])
    }

    func observe(_ jobs: [Job]) {
        defer { previous = Dictionary(uniqueKeysWithValues: jobs.map { ($0.id, $0.state) }) }
        guard let previous else { return }
        for job in jobs where previous[job.id] != job.state {
            guard ["Complete", "Failed"].contains(job.state),
                  UserDefaults.standard.bool(forKey: "notify" + job.state) else { continue }
            let content = UNMutableNotificationContent()
            content.title = job.state == "Complete" ? "Download completed" : "Download failed"
            content.body = job.title
            content.categoryIdentifier = job.state
            content.userInfo = ["job": job.id]
            center.add(UNNotificationRequest(identifier: job.id, content: content, trigger: nil))
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completion: @escaping (UNNotificationPresentationOptions) -> Void) {
        completion([.banner, .list])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completion: @escaping () -> Void) {
        DispatchQueue.main.async {
            if let id = response.notification.request.content.userInfo["job"] as? String {
                let finder = response.actionIdentifier == "finder"
                if let handle = self.handle { handle(id, finder) }
                else { self.pending = (id, finder) }
            }
            completion()
        }
    }
}
