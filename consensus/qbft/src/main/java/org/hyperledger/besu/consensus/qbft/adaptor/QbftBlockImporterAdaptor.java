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
package org.hyperledger.besu.consensus.qbft.adaptor;

import org.hyperledger.besu.consensus.qbft.core.types.QbftBlock;
import org.hyperledger.besu.consensus.qbft.core.types.QbftBlockImporter;
import org.hyperledger.besu.ethereum.ProtocolContext;
import org.hyperledger.besu.ethereum.core.Block;
import org.hyperledger.besu.ethereum.core.BlockImporter;
import org.hyperledger.besu.ethereum.mainnet.BlockImportResult;
import org.hyperledger.besu.ethereum.mainnet.HeaderValidationMode;
import org.hyperledger.besu.ethereum.mainnet.block.access.list.BlockAccessList;

import java.util.Locale;
import java.util.Optional;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Adaptor class to allow a {@link BlockImporter} to be used as a {@link QbftBlockImporter}. */
public class QbftBlockImporterAdaptor implements QbftBlockImporter {

  private static final Logger LOG = LoggerFactory.getLogger(QbftBlockImporterAdaptor.class);

  private final BlockImporter blockImporter;
  private final ProtocolContext context;

  /**
   * Constructs a new Qbft block importer.
   *
   * @param blockImporter The Besu block importer
   * @param context The protocol context
   */
  public QbftBlockImporterAdaptor(
      final BlockImporter blockImporter, final ProtocolContext context) {
    this.blockImporter = blockImporter;
    this.context = context;
  }

  @Override
  public boolean importBlock(
      final QbftBlock block, final Optional<BlockAccessList> blockAccessList) {
    final Block besuBlock = AdaptorUtil.toBesuBlock(block);
    final long startNanos = System.nanoTime();
    final BlockImportResult blockImportResult =
        blockImporter.importBlock(
            context,
            besuBlock,
            HeaderValidationMode.FULL,
            HeaderValidationMode.FULL,
            blockAccessList);
    final double durationMs = (System.nanoTime() - startNanos) / 1_000_000.0;
    LOG.info(
        "QBFT block {} import completed: hash={}, txs={}, gasUsed={}, imported={}, durationMs={}",
        besuBlock.getHeader().getNumber(),
        besuBlock.getHash(),
        besuBlock.getBody().getTransactions().size(),
        besuBlock.getHeader().getGasUsed(),
        blockImportResult.isImported(),
        String.format(Locale.ROOT, "%.3f", durationMs));
    return blockImportResult.isImported();
  }
}
