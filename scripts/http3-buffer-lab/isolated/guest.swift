// Single-use, Apple Silicon, loopback-only lab. No network, host tools or SSH.
import Foundation
import Virtualization

final class Guest: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ virtualMachine: VZVirtualMachine) { exit(0) }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        fputs("Guest terminated with an error: \(error)\n", stderr)
        exit(1)
    }
}

func directory(_ path: String, _ tag: String, writable: Bool = false) -> VZDirectorySharingDeviceConfiguration {
    let config = VZVirtioFileSystemDeviceConfiguration(tag: tag)
    let url = URL(fileURLWithPath: path, isDirectory: true)
    config.share = VZSingleDirectoryShare(directory: VZSharedDirectory(url: url, readOnly: !writable))
    return config
}

let args = CommandLine.arguments
let separateClient = args.count == 6 && args[5] == "--isolate-client"
guard VZVirtualMachine.isSupported, args.count == 5 || separateClient else {
    fputs("Expected Apple virtualization and boot, source, trial and result directories.\n", stderr)
    exit(2)
}

let boot = URL(fileURLWithPath: args[1], isDirectory: true)
let loader = VZLinuxBootLoader(kernelURL: boot.appendingPathComponent("Image"))
loader.initialRamdiskURL = boot.appendingPathComponent("initrd")
loader.commandLine = "console=hvc0 rdinit=/lab-init panic=-1 quiet loglevel=3"
if separateClient { loader.commandLine += " lab_client_cpu=4" }
let config = VZVirtualMachineConfiguration()
config.bootLoader = loader
config.cpuCount = separateClient ? 5 : 4
config.memorySize = 6 * 1024 * 1024 * 1024
config.networkDevices = []
config.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
let console = VZVirtioConsoleDeviceSerialPortConfiguration()
console.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: nil, fileHandleForWriting: .standardOutput)
config.serialPorts = [console]
config.directorySharingDevices = [
    directory(args[2], "source"),
    directory(args[3], "trial"),
    directory(args[4], "results", writable: true),
]
try config.validate()
let delegate = Guest()
let machine = VZVirtualMachine(configuration: config)
machine.delegate = delegate
machine.start { result in
    if case .failure(let error) = result {
        fputs("Guest startup failed: \(error)\n", stderr)
        exit(1)
    }
}
dispatchMain()
