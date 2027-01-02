@testable import App
import XCTest

final class UsageTests: XCTestCase {
    func testThresholdBands() {
        XCTAssertEqual(Threshold.forPercent(0), .normal)
        XCTAssertEqual(Threshold.forPercent(49.9), .normal)
        XCTAssertEqual(Threshold.forPercent(50), .warning50)
        XCTAssertEqual(Threshold.forPercent(79.9), .warning50)
        XCTAssertEqual(Threshold.forPercent(80), .warning80)
        XCTAssertEqual(Threshold.forPercent(94.9), .warning80)
        XCTAssertEqual(Threshold.forPercent(95), .critical95)
        XCTAssertEqual(Threshold.forPercent(140), .critical95)
    }

    func testExitCodes() {
        XCTAssertEqual(Threshold.normal.exitCode, 0)
        XCTAssertEqual(Threshold.warning50.exitCode, 0)
        XCTAssertEqual(Threshold.warning80.exitCode, 0)
        XCTAssertEqual(Threshold.critical95.exitCode, 3)
    }

    func testPercentMath() {
        let snapshot = UsageSnapshot(
            storageBytes: 5_000_000_000,      // 50% of 10 GB
            classAOperations: 800_000,        // 80% of 1M
            classBOperations: 1_000_000       // 10% of 10M
        )
        let percents = metrics(for: snapshot).map(\.percent)
        XCTAssertEqual(percents[0], 50, accuracy: 0.001)
        XCTAssertEqual(percents[1], 80, accuracy: 0.001)
        XCTAssertEqual(percents[2], 10, accuracy: 0.001)
        // Highest metric decides the band.
        XCTAssertEqual(threshold(for: snapshot), .warning80)
    }

    func testOperationClassification() {
        XCTAssertEqual(OperationClass.classify("PutObject"), .classA)
        XCTAssertEqual(OperationClass.classify("ListObjects"), .classA)
        XCTAssertEqual(OperationClass.classify("GetObject"), .classB)
        XCTAssertEqual(OperationClass.classify("HeadObject"), .classB)
        XCTAssertEqual(OperationClass.classify("DeleteObject"), .free)
        XCTAssertEqual(OperationClass.classify("SomethingNew"), .unknown)
    }

    func testUnknownOperationsCountAsClassA() {
        let snapshot = UsageSnapshot(storageBytes: 0, operations: [
            (actionType: "PutObject", requests: 10),
            (actionType: "GetObject", requests: 20),
            (actionType: "DeleteObject", requests: 30),
            (actionType: "SomethingNew", requests: 40),
        ])
        XCTAssertEqual(snapshot.classAOperations, 50)
        XCTAssertEqual(snapshot.classBOperations, 20)
        XCTAssertEqual(snapshot.unknownActions, ["SomethingNew"])
        XCTAssertTrue(formatStatus(snapshot).contains("SomethingNew"))
    }

    func testRoutineFormatIsQuietOneLiner() {
        let line = formatStatus(UsageSnapshot(
            storageBytes: 1_250_000_000,
            classAOperations: 45_100,
            classBOperations: 110_000
        ))
        XCTAssertTrue(line.hasPrefix(":bar_chart: R2 usage (month to date):"))
        XCTAssertTrue(line.contains("storage 1.25 GB/10.00 GB (12.5%)"))
        XCTAssertTrue(line.contains("class A ops 45,100/1,000,000 (4.5%)"))
        XCTAssertFalse(line.contains("\n"))
    }

    func testAlertFormatsAreDistinct() {
        let at50 = formatStatus(UsageSnapshot(
            storageBytes: 5_000_000_000, classAOperations: 0, classBOperations: 0))
        let at80 = formatStatus(UsageSnapshot(
            storageBytes: 0, classAOperations: 850_000, classBOperations: 0))
        let at95 = formatStatus(UsageSnapshot(
            storageBytes: 0, classAOperations: 0, classBOperations: 9_600_000))
        XCTAssertTrue(at50.contains(":warning: R2 free-tier usage past 50%"))
        XCTAssertTrue(at80.contains(":warning: R2 free-tier usage past 80%"))
        XCTAssertTrue(at95.contains(":rotating_light: R2 free-tier usage past 95%"))
    }

    func testFixtureDecoding() throws {
        let json = """
        {"storageBytes": 1250000000, "operations": [
          {"actionType": "PutObject", "requests": 42000},
          {"actionType": "ListObjects", "requests": 3100},
          {"actionType": "GetObject", "requests": 98000},
          {"actionType": "HeadObject", "requests": 12000},
          {"actionType": "DeleteObject", "requests": 5000}
        ]}
        """
        let snapshot = try JSONDecoder()
            .decode(FixtureUsage.self, from: Data(json.utf8)).snapshot()
        XCTAssertEqual(snapshot.storageBytes, 1_250_000_000)
        XCTAssertEqual(snapshot.classAOperations, 45_100)
        XCTAssertEqual(snapshot.classBOperations, 110_000)
        XCTAssertEqual(threshold(for: snapshot), .normal)
    }

    func testGraphQLResponseFolding() throws {
        // Two buckets, two storage readings each: latest per bucket wins,
        // payload + metadata, summed across buckets. Operations classify.
        let json = """
        {"data": {"viewer": {"accounts": [{
          "r2OperationsAdaptiveGroups": [
            {"sum": {"requests": 100}, "dimensions": {"actionType": "PutObject"}},
            {"sum": {"requests": 900}, "dimensions": {"actionType": "GetObject"}}
          ],
          "r2StorageAdaptiveGroups": [
            {"max": {"payloadSize": 1000, "metadataSize": 10, "objectCount": 5},
             "dimensions": {"datetime": "2026-12-19T00:00:00Z", "bucketName": "lake"}},
            {"max": {"payloadSize": 2000, "metadataSize": 20, "objectCount": 9},
             "dimensions": {"datetime": "2026-12-19T12:00:00Z", "bucketName": "lake"}},
            {"max": {"payloadSize": 500, "metadataSize": 5, "objectCount": 2},
             "dimensions": {"datetime": "2026-12-19T12:00:00Z", "bucketName": "archive"}}
          ]
        }]}}}
        """
        let snapshot = try JSONDecoder()
            .decode(CloudflareGraphQL.Response.self, from: Data(json.utf8))
            .snapshot()
        XCTAssertEqual(snapshot.storageBytes, 2020 + 505)
        XCTAssertEqual(snapshot.classAOperations, 100)
        XCTAssertEqual(snapshot.classBOperations, 900)
    }

    func testGraphQLErrorsThrow() {
        let json = #"{"errors": [{"message": "bad token"}]}"#
        XCTAssertThrowsError(
            try JSONDecoder()
                .decode(CloudflareGraphQL.Response.self, from: Data(json.utf8))
                .snapshot()
        )
    }
}
