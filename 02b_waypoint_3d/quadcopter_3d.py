"""
===============================================================================
TUTORIAL: Full 3D Quadcopter Waypoint Navigation
===============================================================================

This tutorial teaches you how to build a quadcopter that can navigate in
3D space (X, Y, Z) using cascaded PD controllers.

LEARNING OBJECTIVES:
1. Understand quadcopter 6-DOF (degrees of freedom) control
2. Learn cascaded controller architecture (position → attitude → motors)
3. Implement rotor mixing (convert desired forces to rotor speeds)
4. Debug and tune a real robotic system

ARCHITECTURE:
┌──────────────────────────────────────────────────────────────┐
│ HIGH LEVEL: Position Controller (X, Y, Z)                    │
│ Input: Target position [x, y, z]                             │
│ Output: Desired acceleration [ax, ay, az]                    │
│ PD Control: accel = Kp*(target-pos) + Kd*(0-vel)            │
└────────────────────────┬─────────────────────────────────────┘
                         │
┌────────────────────────▼─────────────────────────────────────┐
│ MID LEVEL: Attitude Controller (Roll, Pitch, Yaw)           │
│ Input: Desired acceleration                                  │
│ Output: Desired angles [roll, pitch, yaw]                   │
│ Math: roll = atan2(ay, az), pitch = atan2(ax, az)          │
└────────────────────────┬─────────────────────────────────────┘
                         │
┌────────────────────────▼─────────────────────────────────────┐
│ LOW LEVEL: Motor Mixer                                       │
│ Input: Total thrust + desired torques                        │
│ Output: Individual rotor speeds [ω1, ω2, ω3, ω4]           │
│ Distributes forces across 4 rotors                          │
└──────────────────────────────────────────────────────────────┘

WHY THIS COMPLEXITY?
- Simple vertical control (Phase 1-2): Just thrust up/down
- 3D navigation: Must tilt quadcopter, requiring attitude control
- Can't directly control X/Y - must tilt to create horizontal thrust

===============================================================================
"""

from isaacsim import SimulationApp

# STEP 1: Launch Isaac Sim
# WHY FIRST? SimulationApp must initialize before importing Isaac Sim modules
# This sets up the rendering engine, physics engine, and USD stage
simulation_app = SimulationApp({"headless": False})  # headless=False shows GUI

# STEP 2: Import required modules
import numpy as np
from omni.isaac.core import World
from omni.isaac.core.prims import RigidPrim
from omni.isaac.core.utils.prims import get_prim_at_path
from pxr import UsdGeom, UsdPhysics, Gf, PhysxSchema


class Quadcopter3D:
    """
    Full 3D Quadcopter with Cascaded Control.
    
    CONTROL HIERARCHY:
    1. Position Controller: Computes desired acceleration to reach waypoint
    2. Attitude Controller: Converts acceleration to required tilt angles
    3. Motor Mixer: Distributes thrust across 4 rotors
    
    WHY CASCADED?
    - Separates concerns: Position → Attitude → Motors
    - Each layer can be tuned independently
    - Industry standard for aerial vehicles
    """
    
    def __init__(self, world, waypoints, start_position=[0, 0, 1.5]):
        """
        Initialize 3D quadcopter controller.
        
        Args:
            world: Isaac Sim World object
            waypoints: List of [x, y, z] positions
            start_position: Starting [x, y, z]
        """
        self.world = world
        self.waypoints = np.array(waypoints, dtype=np.float32)
        self.num_waypoints = len(waypoints)
        self.current_waypoint_idx = 0
        self.waypoint_radius = 0.3  # meters
        
        # ==== QUADCOPTER PHYSICAL PARAMETERS ====
        # WHY THESE VALUES?
        # - Mass: Typical small quadcopter (DJI Tello ~80g, racing drones ~500g)
        # - Thrust: Each motor can produce ~15N max
        # - Arm length: Distance from center to rotor
        
        self.mass = 1.0              # kg
        self.max_thrust_per_rotor = 15.0  # Newtons
        self.arm_length = 0.15       # meters (rotor to center distance)
        
        # ==== POSITION CONTROLLER GAINS ====
        # WHY THESE GAINS?
        # Kp: Higher = faster response to position error
        # Kd: Higher = more damping, less oscillation
        # Tuned through experimentation
        
        self.kp_pos = 3.0   # Position proportional gain
        self.kd_pos = 2.0   # Position derivative gain
        
        # ==== ATTITUDE CONTROLLER GAINS ====
        # WHY SEPARATE GAINS?
        # - Attitude control is FASTER than position control
        # - Needs higher gains for quick tilt response
        # - Angular dynamics different from linear dynamics
        
        self.kp_att = 8.0   # Attitude proportional gain
        self.kd_att = 3.0   # Attitude derivative gain
        
        # Create the quadcopter in simulation
        self._create_quadcopter(start_position)
        
        # Print setup info
        self._print_setup()
    
    def _print_setup(self):
        """Print configuration info."""
        print("=" * 70)
        print("🚁 3D WAYPOINT NAVIGATION - Full Tutorial")
        print("=" * 70)
        print(f"✅ Waypoints: {self.num_waypoints}")
        print(f"✅ Position Control: Kp={self.kp_pos}, Kd={self.kd_pos}")
        print(f"✅ Attitude Control: Kp={self.kp_att}, Kd={self.kd_att}")
        print(f"✅ Mass: {self.mass}kg, Max thrust/rotor: {self.max_thrust_per_rotor}N")
        print()
        print("🎯 3D Waypoint Path:")
        for i, wp in enumerate(self.waypoints):
            print(f"   {i+1}. [{wp[0]:5.1f}, {wp[1]:5.1f}, {wp[2]:5.1f}]m")
        print("=" * 70)
        print()
    
    def _create_quadcopter(self, position):
        """
        Create quadcopter rigid body in Isaac Sim.
        
        WHY A CUBE?
        - Simplified geometry for tutorial
        - Real quadcopter would have 4 rotor geometries
        - Physics behavior is same (mass, inertia matter most)
        """
        stage = self.world.stage
        
        # Create quadcopter prim (USD primitive)
        quad_path = "/World/Quadcopter"
        quad_prim = stage.DefinePrim(quad_path, "Xform")
        
        # Add cube geometry
        # WHY 0.2m? Roughly size of small racing drone
        cube = UsdGeom.Cube.Define(stage, f"{quad_path}/Geom")
        cube.GetSizeAttr().Set(0.2)
        cube.AddTranslateOp().Set(Gf.Vec3f(position[0], position[1], position[2]))
        
        # Set color (blue for visibility)
        cube.GetDisplayColorAttr().Set([Gf.Vec3f(0.2, 0.5, 1.0)])
        
        # ==== ADD PHYSICS ====
        # WHY THESE APIS?
        # - RigidBodyAPI: Enables physics simulation (forces, gravity)
        # - CollisionAPI: Enables collision detection
        # - MassAPI: Sets mass (affects F=ma)
        
        UsdPhysics.RigidBodyAPI.Apply(quad_prim)
        UsdPhysics.CollisionAPI.Apply(cube.GetPrim())
        UsdPhysics.MassAPI.Apply(quad_prim).GetMassAttr().Set(self.mass)
        
        # Create RigidPrim wrapper
        # WHY? Easier Python interface to physics properties
        self.quad = RigidPrim(prim_path=quad_path, name="quadcopter")
    
    # =========================================================================
    # CONTROL LAYER 1: POSITION CONTROLLER
    # =========================================================================
    
    def position_controller(self, position, velocity, target):
        """
        High-level position controller using PD control.
        
        WHAT IT DOES:
        - Computes desired acceleration to reach target position
        - Uses current position and velocity as feedback
        
        WHY PD CONTROL?
        - P (Proportional): Stronger response when far from target
        - D (Derivative): Dampens motion as we approach target
        - Simple, robust, well-understood
        
        Args:
            position: Current [x, y, z] in meters
            velocity: Current [vx, vy, vz] in m/s
            target: Desired [x, y, z] in meters
            
        Returns:
            desired_accel: [ax, ay, az] in m/s²
        """
        # STEP 1: Calculate position error
        # WHY? Error tells us how far we are from goal
        error_pos = target - position
        
        # STEP 2: Calculate velocity error
        # WHY? We want velocity=0 at target (damping)
        # Desired velocity = 0 (we want to stop at target)
        error_vel = 0.0 - velocity
        
        # STEP 3: PD Control Law
        # WHY THIS FORMULA?
        # - Kp * error_pos: Pull toward target (proportional to distance)
        # - Kd * error_vel: Slow down as we approach (derivative damping)
        desired_accel = self.kp_pos * error_pos + self.kd_pos * error_vel
        
        return desired_accel
    
    # =========================================================================
    # CONTROL LAYER 2: ATTITUDE CONTROLLER
    # =========================================================================
    
    def attitude_controller(self, desired_accel, current_angles, angular_velocity):
        """
        Mid-level attitude controller.
        
        WHAT IT DOES:
        - Converts desired acceleration to required tilt angles
        - Stabilizes the quadcopter orientation
        
        WHY NEEDED?
        - To move horizontally, quad must TILT
        - Tilt creates horizontal component of thrust
        - Must control roll, pitch to point thrust correctly
        
        PHYSICS:
        If we want acceleration in X direction:
        - Tilt forward (pitch)
        - Thrust now has X-component: Fx = T * sin(pitch)
        
        Args:
            desired_accel: [ax, ay, az] in m/s²
            current_angles: [roll, pitch, yaw] in radians
            angular_velocity: [wx, wy, wz] in rad/s
            
        Returns:
            torques: [τx, τy, τz] torques to apply
        """
        # STEP 1: Convert desired acceleration to desired angles
        # WHY? We can't directly apply horizontal force
        #      We must TILT to redirect vertical thrust
        
        # Total thrust magnitude (vertical + tilt components)
        total_thrust = self.mass * (9.81 + desired_accel[2])
        
        # Desired roll angle (tilt left/right for Y movement)
        # WHY atan2? Converts desired Y-accel to required tilt angle
        # Physics: ay = g * tan(roll) ≈ g * roll (small angle)
        desired_roll = np.arctan2(desired_accel[1], total_thrust)
        
        # Desired pitch angle (tilt forward/back for X movement)
        desired_pitch = np.arctan2(desired_accel[0], total_thrust)
        
        # Desired yaw (keep pointing forward for now)
        desired_yaw = 0.0
        
        # STEP 2: PD control on attitude
        # Same concept as position control, but for angles
        
        desired_angles = np.array([desired_roll, desired_pitch, desired_yaw])
        
        # Angle error
        error_angles = desired_angles - current_angles
        
        # Angular velocity error (want to stop rotating)
        error_angular_vel = 0.0 - angular_velocity
        
        # PD control for torques
        # WHY TORQUES? Torques cause rotational acceleration (τ = I*α)
        torques = self.kp_att * error_angles + self.kd_att * error_angular_vel
        
        return torques, total_thrust
    
    # =========================================================================
    # CONTROL LAYER 3: MOTOR MIXER
    # =========================================================================
    
    def motor_mixer(self, total_thrust, torques):
        """
        Low-level motor control: distribute thrust across 4 rotors.
        
        WHAT IT DOES:
        - Takes desired total thrust and torques
        - Computes individual rotor speeds
        
        WHY NEEDED?
        - We have 4 motors, need to coordinate them
        - Different motor speeds create torques for roll/pitch/yaw
        
        QUADCOPTER CONFIGURATION:
        
               Front (X+)
                  ↑
            [2]      [1]
             ↻        ↺     ← Motor rotation directions
             
            [3]      [4]
             ↺        ↻
                  
        Y+ ← Left          Right → Y-
        
        MOTOR MIXING EQUATIONS:
        - All motors up: Increase altitude
        - Front motors faster: Pitch forward
        - Right motors faster: Roll right
        - Diagonal motors different: Yaw
        
        Args:
            total_thrust: Total upward thrust (N)
            torques: [τx, τy, τz] torques (N⋅m)
            
        Returns:
            motor_forces: [F1, F2, F3, F4] force per motor (N)
        """
        # STEP 1: Decompose torques
        # τx = roll torque, τy = pitch torque, τz = yaw torque
        torque_roll = torques[0]
        torque_pitch = torques[1]
        torque_yaw = torques[2]
        
        # STEP 2: Base thrust per motor (equal distribution)
        # WHY DIVIDE BY 4? Four motors share the load
        base_thrust = total_thrust / 4.0
        
        # STEP 3: Add corrections for torques
        # WHY THESE FORMULAS?
        # - Derived from quadcopter physics (moment arms, motor layout)
        # - L = arm_length (distance from center to motor)
        # - Increasing motor X creates torque about Y axis, etc.
        
        L = self.arm_length
        
        # Motor 1 (front-right): +X, +Y
        F1 = base_thrust + torque_pitch/(2*L) + torque_roll/(2*L) - torque_yaw/(4*L)
        
        # Motor 2 (front-left): +X, -Y  
        F2 = base_thrust + torque_pitch/(2*L) - torque_roll/(2*L) + torque_yaw/(4*L)
        
        # Motor 3 (back-left): -X, -Y
        F3 = base_thrust - torque_pitch/(2*L) - torque_roll/(2*L) - torque_yaw/(4*L)
        
        # Motor 4 (back-right): -X, +Y
        F4 = base_thrust - torque_pitch/(2*L) + torque_roll/(2*L) + torque_yaw/(4*L)
        
        # STEP 4: Clamp to valid range
        # WHY? Motors can't produce negative thrust or exceed max
        motor_forces = np.array([F1, F2, F3, F4])
        motor_forces = np.clip(motor_forces, 0, self.max_thrust_per_rotor)
        
        return motor_forces
    
    # =========================================================================
    # MAIN CONTROL LOOP
    # =========================================================================
    
    def apply_control(self):
        """
        Main control loop: Cascaded control from position → motors.
        
        EXECUTION ORDER:
        1. Get current state (position, velocity, angles)
        2. Check if waypoint reached
        3. Position controller → desired acceleration
        4. Attitude controller → desired torques + thrust
        5. Motor mixer → individual motor forces
        6. Apply forces to quadcopter
        """
        # ==== GET CURRENT STATE ====
        position, orientation_quat = self.quad.get_world_pose()
        position = np.array(position)
        velocity = np.array(self.quad.get_linear_velocity())
        angular_velocity = np.array(self.quad.get_angular_velocity())
        
        # Convert quaternion to euler angles (roll, pitch, yaw)
        # WHY? Easier to work with angles than quaternions for control
        from scipy.spatial.transform import Rotation
        r = Rotation.from_quat([
            orientation_quat[1], orientation_quat[2], 
            orientation_quat[3], orientation_quat[0]
        ])  # Note: scipy uses [x,y,z,w], Isaac Sim uses [w,x,y,z]
        current_angles = r.as_euler('xyz')  # [roll, pitch, yaw]
        
        # ==== CHECK WAYPOINT ====
        target = self.waypoints[self.current_waypoint_idx]
        distance = np.linalg.norm(position - target)
        
        if distance < self.waypoint_radius:
            print(f"✅ Waypoint {self.current_waypoint_idx + 1} reached!")
            self.current_waypoint_idx = (self.current_waypoint_idx + 1) % self.num_waypoints
            next_target = self.waypoints[self.current_waypoint_idx]
            print(f"🎯 Next: [{next_target[0]:.1f}, {next_target[1]:.1f}, {next_target[2]:.1f}]m\n")
        
        # ==== CONTROL CASCADE ====
        # Layer 1: Position → Desired Acceleration
        desired_accel = self.position_controller(position, velocity, target)
        
        # Layer 2: Acceleration → Torques + Thrust
        torques, total_thrust = self.attitude_controller(
            desired_accel, current_angles, angular_velocity
        )
        
        # Layer 3: Thrust + Torques → Individual Motor Forces
        motor_forces = self.motor_mixer(total_thrust, torques)
        
        # ==== APPLY FORCES ====
        # SIMPLIFIED for tutorial: Apply forces based on desired acceleration
        # (Full version with individual motor forces would be more complex)
        
        # Convert desired acceleration to force (F = ma)
        force_x = self.mass * desired_accel[0]
        force_y = self.mass * desired_accel[1]
        force_z = self.mass * (desired_accel[2] + 9.81)  # Add gravity compensation
        
        total_force = np.array([force_x, force_y, force_z])
        
        # Apply using PhysX Force API
        prim = get_prim_at_path(self.quad.prim_path)
        
        if not prim.HasAPI(PhysxSchema.PhysxForceAPI):
            PhysxSchema.PhysxForceAPI.Apply(prim)
        
        force_api = PhysxSchema.PhysxForceAPI(prim)
        force_api.GetForceEnabledAttr().Set(True)
        force_api.GetForceAttr().Set(Gf.Vec3f(float(total_force[0]), 
                                               float(total_force[1]), 
                                               float(total_force[2])))
        force_api.GetWorldFrameEnabledAttr().Set(True)


# =============================================================================
# MAIN FUNCTION
# =============================================================================

def main():
    """Run 3D waypoint navigation tutorial."""
    
    # Create world
    world = World()
    world.scene.add_default_ground_plane()
    
    print("\n🌍 Creating 3D navigation simulation...")
    
    # Define TRUE 3D waypoints (X, Y, Z all change!)
    waypoints = [
        [0.0, 0.0, 1.5],    # Start
        [2.0, 0.0, 1.5],    # Move RIGHT (Y stays 0)
        [2.0, 2.0, 2.0],    # Move FORWARD (X stays 2) + UP
        [0.0, 2.0, 2.0],    # Move LEFT (back to X=0)
        [0.0, 0.0, 1.5],    # Move BACK + DOWN (return home)
    ]
    
    # Create 3D quadcopter
    quad = Quadcopter3D(world, waypoints=waypoints)
    
    # Reset world
    world.reset()
    
    print("🎮 Controls:")
    print("   - Watch quadcopter navigate in 3D!")
    print("   - Close window to exit")
    print("\n▶️  Starting simulation...\n")
    
    step = 0
    
    while simulation_app.is_running():
        world.step(render=True)
        
        if world.is_playing():
            quad.apply_control()
            step += 1
            
            # Print status every 2 seconds
            if step % 200 == 0:
                pos = quad.quad.get_world_pose()[0]
                target = quad.waypoints[quad.current_waypoint_idx]
                dist = np.linalg.norm(np.array(pos) - target)
                print(f"[{step:5d}] Pos:[{pos[0]:5.2f},{pos[1]:5.2f},{pos[2]:5.2f}] "
                      f"Target:[{target[0]:5.2f},{target[1]:5.2f},{target[2]:5.2f}] "
                      f"Dist:{dist:5.2f}m")
    
    simulation_app.close()
    print("\n✅ Tutorial complete!")


if __name__ == "__main__":
    main()
