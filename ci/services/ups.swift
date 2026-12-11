// A fake UPS for the macOS power test: each line on stdin ("ac" or "battery") sets its state.
import Foundation

// The SDK has no header for these IOKit functions, so they are looked up at run time.
typealias Create = @convention(c) (UnsafeMutablePointer<OpaquePointer?>) -> Int32
typealias SetDetails = @convention(c) (OpaquePointer, CFDictionary) -> Int32
let iokit = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_NOW)
guard let createSymbol = dlsym(iokit, "IOPSCreatePowerSource"),
    let setSymbol = dlsym(iokit, "IOPSSetPowerSourceDetails")
else {
    print("IOKit has no IOPSCreatePowerSource")
    exit(1)
}
let create = unsafeBitCast(createSymbol, to: Create.self)
let setDetails = unsafeBitCast(setSymbol, to: SetDetails.self)

var created: OpaquePointer? = nil
let result = create(&created)
guard result == 0, let source = created else {
    print("IOPSCreatePowerSource failed: \(result)")
    exit(1)
}
while let state = readLine() {
    let details: [String: Any] = [
        "Name": "Akela test UPS", "Type": "UPS", "Transport Type": "USB", "Is Present": true,
        "Power Source State": state == "battery" ? "Battery Power" : "AC Power",
        "Current Capacity": 50, "Max Capacity": 100,
    ]
    print("\(state): \(setDetails(source, details as CFDictionary))")
    fflush(stdout)
}
