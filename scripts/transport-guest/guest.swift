// Single-use ARM Linux host. Two pinned read-only tar disks and a write-only console.
import Foundation
import Virtualization

final class Guest: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ virtualMachine: VZVirtualMachine) { exit(0) }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        fputs("Guest stopped unexpectedly.\n", stderr)
        exit(1)
    }
}

let args = CommandLine.arguments
guard args.count == 5, VZVirtualMachine.isSupported, ["inventory", "permissions", "separation", "switch"].contains(args[4]) else {
    fputs("Expected boot directory, image, payload and guest role.\n", stderr)
    exit(2)
}
let boot = URL(fileURLWithPath: args[1], isDirectory: true)
let loader = VZLinuxBootLoader(kernelURL: boot.appendingPathComponent("Image"))
loader.initialRamdiskURL = boot.appendingPathComponent("initrd")
loader.commandLine = "console=hvc0 rdinit=/lab-init panic=-1 quiet loglevel=3 ae_disposable=" + args[4]
    + " systemd.unit=ae-qualification.service systemd.show_status=false systemd.log_level=warning"
let config = VZVirtualMachineConfiguration()
config.bootLoader = loader
config.cpuCount = 4
config.memorySize = 6 * 1024 * 1024 * 1024
config.networkDevices = []
config.directorySharingDevices = []
config.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
let console = VZVirtioConsoleDeviceSerialPortConfiguration()
console.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: nil, fileHandleForWriting: .standardOutput)
config.serialPorts = [console]
config.storageDevices = try args[2...3].map {
    let disk = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: $0), readOnly: true)
    return VZVirtioBlockDeviceConfiguration(attachment: disk)
}
try config.validate()
let delegate = Guest()
let machine = VZVirtualMachine(configuration: config)
machine.delegate = delegate
machine.start { result in
    if case .failure = result {
        fputs("Guest failed to start.\n", stderr)
        exit(1)
    }
}
dispatchMain()
