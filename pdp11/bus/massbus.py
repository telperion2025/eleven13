"""
Massbus registers and codes (spec §6.1), 11/70 only: the RH70 controller at
176700 and the disk drives behind it (devices/rh70_rp.py).

The window holds the controller's own registers and, through a fixed map in the
RH70, the registers of whichever drive RHCS2 <2:0> selects:

    176700 RHCS1  control/status 1 (function code: in the drive)
    176702 RHWC   word count, two's complement
    176704 RHBA   bus address <15:0>
    176706 RPDA   disk address: <13:8> track, <5:0> sector   (drive)
    176710 RHCS2  control/status 2: unit select, controller errors
    176712 RPDS   drive status                               (drive)
    176714 RPER1  drive error 1                              (drive)
    176716 RPAS   attention summary, one bit per drive       (all drives)
    176720 RPLA   look-ahead: sector under the heads         (drive)
    176722 RHDB   data buffer
    176724 RPMR   maintenance                                (drive)
    176726 RPDT   drive type                                 (drive)
    176730 RPSN   serial number                              (drive)
    176732 RPOF   offset                                     (drive)
    176734 RPDC   desired cylinder                           (drive)
    176736 RPCC   current cylinder; RMHR on RM-type drives   (drive)
    176740-176746 error registers 2 and 3, ECC position and pattern (drive)
    176750 RHBAE  bus address <21:16>
    176752 RHCS3  control/status 3

Data moves to and from 22-bit physical memory, (RHBAE << 16) | RHBA; the Unibus
map is not involved.

References: PDP-11/70 Processor Handbook, Massbus chapter; RP06 and RH70
manuals; SIMH pdp11_rh.c and pdp11_rp.c.
"""

from __future__ import annotations

RH70_BASE = 0o176700
RH70_WINDOW = 0o54

RHCS1, RHWC, RHBA, RPDA, RHCS2, RPDS, RPER1, RPAS = range(0o00, 0o20, 2)
RPLA, RHDB, RPMR, RPDT, RPSN, RPOF, RPDC, RPCC = range(0o20, 0o40, 2)
RPER2, RPER3, RPEC1, RPEC2, RHBAE, RHCS3 = range(0o40, 0o54, 2)

# -- RHCS1 ------------------------------------------------------------------------
CS1_GO = 0o000001
CS1_FNC_MASK = 0o000076
CS1_FNC_SHIFT = 1
CS1_IE = 0o000100
CS1_DONE = 0o000200          # ready for a data transfer
CS1_UAE_MASK = 0o001400      # bus address <17:16>, the same bits as RHBAE <1:0>
CS1_UAE_SHIFT = 8
CS1_DVA = 0o004000           # drive available
CS1_TRE = 0o040000           # transfer error
CS1_SC = 0o100000            # special condition: a transfer error or an attention

# -- RHCS2 ------------------------------------------------------------------------
CS2_UNIT_MASK = 0o000007
CS2_UAI = 0o000010           # do not increment the bus address
CS2_PAT = 0o000020
CS2_CLR = 0o000040           # clear the controller and all drives
CS2_IR = 0o000100
CS2_OR = 0o000200
CS2_MDPE = 0o000400
CS2_MXF = 0o001000
CS2_PGE = 0o002000           # transfer command while one is running
CS2_NEM = 0o004000           # nonexistent memory
CS2_NED = 0o010000           # nonexistent drive
CS2_PE = 0o020000
CS2_WCE = 0o040000           # write check mismatch
CS2_DLT = 0o100000
CS2_RW = CS2_UNIT_MASK | CS2_UAI | CS2_PAT | CS2_MXF | CS2_PE
CS2_ERR = CS2_MDPE | CS2_MXF | CS2_PGE | CS2_NEM | CS2_NED | CS2_PE | CS2_WCE | CS2_DLT

# -- RHCS3 ------------------------------------------------------------------------
CS3_WCE = 0o004000           # write check mismatch (even word)
CS3_ERR = 0o174000
CS3_RW = CS1_IE | 0o17

# -- function codes (RHCS1 <5:1>) ---------------------------------------------------
FNC_NOP = 0o00
FNC_UNLOAD = 0o01
FNC_SEEK = 0o02
FNC_RECALIBRATE = 0o03
FNC_DRIVE_CLEAR = 0o04
FNC_RELEASE = 0o05
FNC_OFFSET = 0o06
FNC_RETURN = 0o07            # return to centreline
FNC_PRESET = 0o10            # read-in preset
FNC_PACK_ACK = 0o11
FNC_SEARCH = 0o14
FNC_WRITE_CHECK = 0o24       # this and higher codes are data transfers
FNC_WRITE = 0o30
FNC_WRITE_HEADER = 0o31
FNC_READ = 0o34
FNC_READ_HEADER = 0o35

# -- RPDS -------------------------------------------------------------------------
DS_OFM = 0o000001            # offset mode
DS_VV = 0o000100             # volume valid: acknowledged since the pack was loaded
DS_DRY = 0o000200            # drive ready
DS_DPR = 0o000400            # drive present
DS_LST = 0o002000            # last sector of the pack transferred
DS_MOL = 0o010000            # medium on line
DS_PIP = 0o020000            # positioning in progress
DS_ERR = 0o040000            # an error register is not zero
DS_ATA = 0o100000            # attention

# -- RPER1 ------------------------------------------------------------------------
ER1_ILF = 0o000001           # illegal function
ER1_RMR = 0o000004           # register written while the drive was busy
ER1_AOE = 0o001000           # ran off the end of the pack
ER1_IAE = 0o002000           # invalid address
ER1_UNS = 0o040000           # no pack

# -- RPDA -------------------------------------------------------------------------
RPDA_TRACK_SHIFT = 8
RPDA_FIELD_MASK = 0o77
RPDA_MASK = 0o037477
RPDC_MASK = 0o001777
RPOF_MASK = 0o016377

VECTOR_RP = 0o000254
BR_LEVEL = 5

# Timing model (§5.6), in bus cycles of about 1 us. RP06: 7 ms to the next
# cylinder, 53 ms across the pack.
SEEK_BASE_CYCLES = 7000
SEEK_PER_CYL_CYCLES = 56
SEARCH_CYCLES = 100            # finding the sector once on the cylinder
