/*
 * Copyright contributors to Besu.
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with
 * the License. You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
pragma solidity ^0.8.20;

/// Contract exercising the different resource dimensions measured by the benchmark.
contract LoadTarget {
    uint256 public counter;
    uint256 public lastSum;
    mapping(uint256 => uint256) public slots;

    /// CPU heavy: keccak loop, then a single state write (same as the original EvmBurner).
    function burnCpu(uint256 iterations) external {
        bytes32 hash = keccak256(abi.encodePacked(block.timestamp, msg.sender));
        for (uint256 i = 0; i < iterations; i++) {
            hash = keccak256(abi.encodePacked(hash, i));
        }
        uint256 c = counter;
        slots[c] = uint256(hash);
        counter = c + 1;
    }

    /// I/O write heavy: writes n fresh storage slots.
    function writeSlots(uint256 n) external {
        uint256 c = counter;
        for (uint256 i = 0; i < n; i++) {
            slots[c + i] = c + i + 1;
        }
        counter = c + n;
    }

    /// I/O read heavy: reads n storage slots starting from start, mostly cold.
    function readSlots(uint256 start, uint256 n) external {
        uint256 sum = 0;
        for (uint256 i = 0; i < n; i++) {
            sum += slots[start + i];
        }
        lastSum = sum;
    }
}

/// Minimal ERC-20 like token, exposing the standard transfer(address,uint256) selector.
/// Senders are credited on the fly so that no setup transactions are needed.
contract MiniToken {
    mapping(address => uint256) public balanceOf;

    event Transfer(address indexed from, address indexed to, uint256 value);

    function transfer(address to, uint256 value) external returns (bool) {
        if (balanceOf[msg.sender] < value) {
            balanceOf[msg.sender] += 1e30;
        }
        balanceOf[msg.sender] -= value;
        balanceOf[to] += value;
        emit Transfer(msg.sender, to, value);
        return true;
    }
}
