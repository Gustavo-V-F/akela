// A fake UPS for the macOS power test: each line on stdin ("ac" or "battery") sets its state.
import Foundation
import IOKit.ps

var source: IOPSPowerSourceID? = nil
let created = IOPSCreatePowerSource(&source)
guard created == kIOReturnSuccess, let source else {
    print("IOPSCreatePowerSource failed: \(created)")
    exit(1)
}
while let state = readLine() {
    let details: [String: Any] = [
        "Name": "Akela test UPS", "Type": "UPS", "Transport Type": "USB", "Is Present": true,
        "Power Source State": state == "battery" ? "Battery Power" : "AC Power",
        "Current Capacity": 50, "Max Capacity": 100,
    ]
    print("\(state): \(IOPSSetPowerSourceDetails(source, details as CFDictionary))")
    fflush(stdout)
}
