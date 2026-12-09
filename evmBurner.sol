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
pragma solidity ^0.8.0;

contract EvmBurner {
    uint256 public totalOperations;
    mapping(uint256 => bytes32) public stateStorage;

    // This function burns CPU via crypto loops and hits disk via state writes (SSTORE)
    function executeHeavyTask(uint256 iterations) public {
        bytes32 hash = keccak256(abi.encodePacked(block.timestamp, msg.sender));

        // 1. CPU Load: Intensive cryptographic hashing loop
        for (uint256 i = 0; i < iterations; i++) {
            hash = keccak256(abi.encodePacked(hash, i));
        }

        // 2. Disk I/O Load: Writing directly to the blockchain state
        uint256 currentSlot = totalOperations;
        stateStorage[currentSlot] = hash;
        totalOperations = currentSlot + 1;
    }
}
