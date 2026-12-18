import Foundation
import Security

/// Store endpoint and password atomically. Changing hosts never reuses an old password.
struct AuthStore: Codable {
  let endpoint: String
  let password: String

  private static func query() throws -> [String: Any] {
    guard let group = Bundle.main.object(forInfoDictionaryKey: "WSKeychainGroup") as? String,
      !group.isEmpty
    else { throw URLError(.userAuthenticationRequired) }
    return [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: "com.houston.workswitch.auth",
      kSecAttrAccount as String: "gateway",
      kSecAttrAccessGroup as String: group,
    ]
  }
  static func load() throws -> AuthStore {
    var q = try query()
    q[kSecReturnData as String] = true
    var item: CFTypeRef?
    guard SecItemCopyMatching(q as CFDictionary, &item) == errSecSuccess, let data = item as? Data
    else {
      throw URLError(.userAuthenticationRequired)
    }
    return try JSONDecoder().decode(Self.self, from: data)
  }
  func save() throws {
    let q = try Self.query()
    let value: [String: Any] = [
      kSecValueData as String: try JSONEncoder().encode(self),
      kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
    ]
    let result = SecItemUpdate(q as CFDictionary, value as CFDictionary)
    if result == errSecItemNotFound {
      guard SecItemAdd(q.merging(value) { _, new in new } as CFDictionary, nil) == errSecSuccess
      else {
        throw URLError(.cannotCreateFile)
      }
    } else if result != errSecSuccess {
      throw URLError(.cannotWriteToFile)
    }
  }
  static func clear() throws {
    let code = SecItemDelete(try query() as CFDictionary)
    if code != errSecSuccess && code != errSecItemNotFound { throw URLError(.cannotRemoveFile) }
  }
  func snapshot() async throws -> WorkReport {
    guard let base = validatedEndpoint(endpoint, httpsOnly: true), !password.isEmpty
    else { throw URLError(.badURL) }
    var request = URLRequest(url: base.appendingPathComponent("api/v1/snapshot"))
    request.setValue("Bearer " + password, forHTTPHeaderField: "Authorization")
    request.timeoutInterval = 12
    let config = URLSessionConfiguration.ephemeral
    config.httpShouldSetCookies = false
    config.urlCache = nil
    let client = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    defer { client.invalidateAndCancel() }
    let (data, response) = try await client.data(for: request)
    guard (response as? HTTPURLResponse)?.statusCode == 200 else {
      throw URLError(.badServerResponse)
    }
    return try WorkReport.decode(data)
  }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }
}
